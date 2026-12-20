"""Agent loop, tools and reviewer, driven by a scripted fake LLM (no network, no keys).

Only the 'ncc_compliance' analysis is used here, so no EnergyPlus run is needed.
"""

from __future__ import annotations

import json

from ausbpa.agent import run
from ausbpa.agent.reviewer import extract_numbers, is_supported, unsupported_numbers
from ausbpa.agent.tools import AGENT_TOOLS, ASSESS_TOOL, defaults_used
from ausbpa.llm.client import Reply, Usage, _clean_message, load_dotenv

RAW_SPEC = {
    "location": "sydney", "storeys": 2, "length_m": 30, "width_m": 20,
    "wwr": {"north": 0.4, "east": 0.3, "south": 0.2, "west": 0.3},
    "envelope": {"roof_r": 3.2, "wall_r": 1.4, "glazing_u": 4.0, "glazing_shgc": 0.45},
}
TASK = ("A 2-storey office in Sydney, 30 m east-west by 20 m north-south. Window-to-wall "
        "ratios: north 40%, east 30%, south 20%, west 30%. Roof R3.2, walls R1.4, glazing "
        "U4.0 with SHGC 0.45. Does the fabric meet the NCC?")


class FakeLLM:
    """Returns scripted tool calls in order and records what it was sent."""

    def __init__(self, script: list[list[tuple[str, dict]]]):
        self.script = list(script)
        self.usage = Usage()
        self.name = "fake:scripted"
        self.sent: list[list[dict]] = []

    def chat(self, messages, tools=None, tool_choice=None, refresh=False) -> Reply:
        self.sent.append(json.loads(json.dumps(messages)))
        self.refreshes = getattr(self, "refreshes", 0) + refresh
        calls = self.script.pop(0)
        msg = {"role": "assistant", "content": None, "tool_calls": [
            {"id": f"call_{len(self.sent)}_{i}", "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}
            for i, (name, args) in enumerate(calls)]}
        reply = Reply(msg, {"prompt_tokens": 100, "completion_tokens": 10}, 0.0, cached=False)
        self.usage.add(reply)
        return reply


def assess_call(spec: dict) -> tuple[str, dict]:
    return ("assess_building", {"spec": spec, "analyses": ["ncc_compliance"]})


def test_tool_schemas_are_self_contained():
    text = json.dumps(AGENT_TOOLS)
    assert "$ref" not in text and "$defs" not in text and '"title"' not in text
    props = ASSESS_TOOL["function"]["parameters"]["properties"]["spec"]["properties"]
    assert set(props["location"]["enum"]) >= {"sydney", "thredbo"}
    assert props["envelope"]["required"] == ["roof_r", "wall_r", "glazing_u", "glazing_shgc"]


def test_defaults_used_lists_what_the_model_left_out():
    used = defaults_used(RAW_SPEC)
    assert used["floor_to_floor_m"] == 3.6
    assert used["envelope.roof_solar_absorptance"] is None  # unknown roof colour
    assert used["systems.heating_cop"] == 3.0 and used["systems.lighting_w_m2"] == 6.0
    assert "envelope.roof_r" not in used and "location" not in used


def test_invalid_spec_is_repaired_then_answered():
    bad = {**RAW_SPEC, "wwr": {"north": 40, "east": 30, "south": 20, "west": 30}}
    llm = FakeLLM([
        [assess_call(bad)],
        [assess_call(RAW_SPEC)],
        [("final_answer", {"status": "answered", "ncc_fabric_compliant": False,
                           "failed_clauses": ["J4D4(1)", "J4D4(2)"],
                           "message": "Fails J4D4(1): roof R3.2 is below the R3.7 minimum."})],
    ])
    result = run(TASK, llm)
    assert result.status == "answered"
    assert result.validation_errors == 1
    assert len(result.specs) == 1 and result.specs[0]["wwr"]["north"] == 0.4
    assert result.unsupported_numbers_final == [] and not result.repaired
    assert result.llm_calls == 3
    # the validation errors were sent back to the model
    tool_reply = json.loads(llm.sent[1][-1]["content"])
    assert tool_reply["ok"] is False and tool_reply["errors"][0]["field"].startswith("wwr")


def test_reviewer_forces_one_repair_for_unsupported_numbers():
    llm = FakeLLM([
        [assess_call(RAW_SPEC)],
        [("final_answer", {"status": "answered", "message": "EUI is about 123.4 kWh/m2."})],
        [("final_answer", {"status": "answered", "message": "Fails J4D4(1); see the table."})],
    ])
    result = run(TASK, llm)
    assert result.repaired
    assert result.unsupported_numbers_initial == [123.4]
    assert result.unsupported_numbers_final == []
    assert "Reviewer" in llm.sent[2][-1]["content"]


def test_ask_user_without_a_human_ends_as_needs_clarification():
    llm = FakeLLM([[("ask_user", {"question": "What is the glazing U-value?"})]])
    result = run("An office in Sydney. What is its energy use?", llm)
    assert result.status == "needs_clarification"
    assert "U-value" in result.message and result.llm_calls == 1


def test_ask_user_with_a_human_continues():
    llm = FakeLLM([
        [("ask_user", {"question": "Which city?"})],
        [("final_answer", {"status": "out_of_scope", "message": "Hobart is not supported."})],
    ])
    result = run("An office. Energy use?", llm, ask_user=lambda q: "Hobart")
    assert result.status == "out_of_scope"
    assert json.loads(llm.sent[1][-1]["content"])["answer"] == "Hobart"


def test_llm_only_mode_cannot_use_tools():
    llm = FakeLLM([[assess_call(RAW_SPEC)],
                   [("final_answer", {"status": "answered", "eui_kwh_m2": 140.0,
                                      "message": "Roughly 140 kWh/m2."})]])
    result = run(TASK, llm, mode="llm_only")
    assert result.specs == [] and result.tool_calls[0]["ok"] is False
    assert result.unsupported_numbers_final == [140.0] and not result.repaired


def test_number_extraction_skips_clauses_and_units():
    text = ("J4D6(1) requires U2.0 (S37C3, Spec 34); walls R1.4; saves 15,725 kWh over "
            "3,000 m2; CO2 falls; Table J4D6a")
    assert extract_numbers(text) == [2.0, 1.4, 15725.0, 3000.0]


def test_number_matching_allows_rounding_and_unit_scaling():
    ledger = {77.04, 15725.4, 0.068}
    assert is_supported(77.0, ledger) and is_supported(77, ledger)
    assert is_supported(15.7, ledger)  # MWh
    assert is_supported(6.8, ledger)  # percent of a fraction
    assert not is_supported(81.0, ledger)
    assert not is_supported(140.0, {1.4})  # no arbitrary rescaling
    assert unsupported_numbers("3 storeys, EUI 77.0 and 99.9", ledger) == [99.9]


def test_replayed_messages_keep_gemini_signatures_and_drop_extras():
    raw = {"role": "assistant", "content": None, "reasoning": "secret chain",
           "tool_calls": [{"id": "a", "type": "function", "index": 0,
                           "function": {"name": "f", "arguments": "{}"},
                           "extra_content": {"google": {"thought_signature": "sig"}}}]}
    clean = _clean_message(raw)
    assert "reasoning" not in clean
    assert clean["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "sig"
    assert "index" not in clean["tool_calls"][0]


def test_dotenv_does_not_override_environment(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('AUSBPA_TEST_A="from file"\nAUSBPA_TEST_B=file\n# comment\n')
    monkeypatch.setenv("AUSBPA_TEST_B", "from env")
    monkeypatch.delenv("AUSBPA_TEST_A", raising=False)
    load_dotenv(env)
    import os

    assert os.environ["AUSBPA_TEST_A"] == "from file"
    assert os.environ["AUSBPA_TEST_B"] == "from env"


def test_rejected_tool_call_is_shown_to_the_model_and_retried():
    from ausbpa.llm import ToolCallRejected

    class RejectingOnce(FakeLLM):
        def chat(self, messages, tools=None, tool_choice=None, refresh=False):
            if not getattr(self, "rejected", False):
                self.rejected = True
                self.sent.append(json.loads(json.dumps(messages)))
                raise ToolCallRejected("`/best_retrofit`: expected string, but got null")
            return super().chat(messages, tools, tool_choice, refresh)

    llm = RejectingOnce([[("final_answer", {"status": "out_of_scope", "message": "No."})]])
    result = run("A hospital in Darwin.", llm)
    assert result.status == "out_of_scope" and result.tool_rejections == 1
    assert "rejected by the API" in llm.sent[-1][-1]["content"]


def test_optional_answer_fields_accept_null():
    from ausbpa.agent.tools import FINAL_TOOL

    props = FINAL_TOOL["function"]["parameters"]["properties"]
    for field in ("eui_kwh_m2", "ncc_fabric_compliant", "failed_clauses", "best_retrofit"):
        assert "null" in props[field]["type"]
    assert None in props["best_retrofit"]["enum"]


def test_empty_replies_are_nudged_then_resampled():
    llm = FakeLLM([
        [assess_call(RAW_SPEC)],
        [],  # empty reply: no text, no tool call
        [],  # still empty after the nudge
        [("final_answer", {"status": "answered", "message": "Fails J4D4(1)."})],
    ])
    result = run(TASK, llm)
    assert result.status == "answered" and result.message == "Fails J4D4(1)."
    assert llm.refreshes == 1  # the resample bypassed the cache
    assert all(m.get("content") or m.get("tool_calls") or m["role"] != "assistant"
               for m in result.transcript)  # empty replies are not kept


def test_extra_api_keys_are_listed_in_order_without_duplicates(monkeypatch):
    from ausbpa.llm.client import LLM, api_keys

    monkeypatch.setenv("AUSBPA_FAKE_KEY", "k1")
    monkeypatch.setenv("AUSBPA_FAKE_KEYS", ' k2, "k3" ,k1,, ')
    assert api_keys("AUSBPA_FAKE_KEY") == ["k1", "k2", "k3"]
    monkeypatch.setenv("AUSBPA_FAKE_KEY", "k1,k4")  # a list in the primary variable works too
    assert api_keys("AUSBPA_FAKE_KEY") == ["k1", "k4", "k2", "k3"]
    monkeypatch.setenv("AUSBPA_FAKE_KEY", "k1")
    llm = LLM("gemini")
    llm.spec = type(llm.spec)(llm.spec.base_url, "AUSBPA_FAKE_KEY", "m", 0.0)
    assert llm._next_key() and llm._next_key() and not llm._next_key()
    assert llm._key_index == 2
