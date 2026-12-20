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
                           "failed_clauses": ["J4D4(1)"],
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


def test_number_matching_allows_rounding_and_marked_unit_conversions():
    ledger = {77.04, 15725.4, 0.068}
    assert is_supported(77.0, ledger) and is_supported(77, ledger)
    assert is_supported(15.7, ledger, mega=True)  # "15.7 MWh"
    assert not is_supported(15.7, ledger)  # a bare 15.7 is not 15,725 kWh
    assert is_supported(6.8, ledger, percent=True)  # "6.8%" of a fraction
    assert not is_supported(6.8, ledger)
    assert not is_supported(81.0, ledger)
    assert not is_supported(140.0, {1.4})  # no arbitrary rescaling
    assert unsupported_numbers("3 storeys, EUI 77.0 and 99.9", ledger) == [99.9]
    assert unsupported_numbers("saves 15.7 MWh and 6.8%", ledger) == []
    assert unsupported_numbers("about 30% of the roof", {0.3}) == []
    assert unsupported_numbers("about 30 kWh/m2", {0.3}) == [30.0]  # not a percent
    from ausbpa.agent.reviewer import ledger_from

    stated = ledger_from(["north 40% glazed; walls R1.4; 55 kWh"])
    assert unsupported_numbers("north WWR 0.40", stated) == []  # the user's own 40%
    assert unsupported_numbers("SHGC 0.55", stated) == [0.55]  # 55 kWh is not a percent


def test_signs_and_small_numbers_with_units_are_checked():
    ledger = {-15.0, 8.2}
    assert unsupported_numbers("energy changes by -15%", ledger) == []
    assert unsupported_numbers("energy changes by +15%", ledger) == [15.0]
    assert unsupported_numbers("it saves 15%", ledger) == []  # unsigned: magnitude only
    assert unsupported_numbers("a 3-storey office in zone 5", set()) == []
    assert unsupported_numbers("uses 7 kWh/m2 for heating", set()) == [7.0]
    assert unsupported_numbers("range R3.2-R3.7", {3.2, 3.7}) == []  # a dash, not a sign


def test_prompt_examples_are_not_in_the_ledger():
    from ausbpa.agent.prompts import AGENT_SYSTEM, PROMPT_FACTS
    from ausbpa.agent.reviewer import review

    assert "40% means 0.4" in AGENT_SYSTEM and 40.0 not in PROMPT_FACTS
    r = review({"status": "answered", "message": "EUI is 40 kWh/m2; storey height 3.6 m"},
               "An office.", [], facts=PROMPT_FACTS)
    assert r.unsupported == [40.0]  # 3.6 m is a stated default, 40 is not a fact


def test_contradicting_fields_trigger_a_repair():
    llm = FakeLLM([
        [assess_call(RAW_SPEC)],
        [("final_answer", {"status": "answered", "ncc_fabric_compliant": True,
                           "failed_clauses": [], "message": "It passes."})],
        [("final_answer", {"status": "answered", "ncc_fabric_compliant": False,
                           "failed_clauses": ["J4D4(1)"], "message": "Fails J4D4(1)."})],
    ])
    result = run(TASK, llm)
    assert result.repaired and result.status == "answered"
    assert any("ncc_fabric_compliant" in x for x in result.inconsistent_fields_initial)
    assert result.inconsistent_fields_final == []
    assert "contradict the tool results" in llm.sent[2][-1]["content"]


def test_fields_without_supporting_analysis_are_flagged():
    from ausbpa.agent.reviewer import field_issues

    issues = field_issues({"eui_kwh_m2": 80, "best_retrofit": "cool_roof"},
                          [{"ok": True, "ncc_compliance": {"overall": "pass", "checks": []}}])
    assert len(issues) == 2
    ranked = [{"measure": "led_lighting", "saving_kwh": 100.0},
              {"measure": "cool_roof", "saving_kwh": 99.5}]  # within 1%: a tie
    assert field_issues({"best_retrofit": "cool_roof"}, [{"ok": True, "retrofits": ranked}]) == []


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


def test_empty_after_resample_is_no_answer_not_answered():
    llm = FakeLLM([[assess_call(RAW_SPEC)], [], [], []])
    result = run(TASK, llm)
    assert result.status == "no_answer" and result.answer == {}
    assert llm.refreshes == 1


def test_plain_text_answers_are_reviewed():
    class TextThenTool(FakeLLM):
        def chat(self, messages, tools=None, tool_choice=None, refresh=False):
            if self.script and self.script[0] == "TEXT":
                self.script.pop(0)
                self.sent.append(json.loads(json.dumps(messages)))
                msg = {"role": "assistant", "content": "The EUI is 123.4 kWh/m2."}
                reply = Reply(msg, {"prompt_tokens": 1, "completion_tokens": 1}, 0.0, False)
                self.usage.add(reply)
                return reply
            return super().chat(messages, tools, tool_choice, refresh)

    llm = TextThenTool([[assess_call(RAW_SPEC)], "TEXT", "TEXT",
                        [("final_answer", {"status": "answered", "message": "Fails J4D4(1)."})]])
    result = run(TASK, llm)
    assert result.unsupported_numbers_initial == [123.4] and result.repaired
    assert result.answer_source == "final_answer" and result.unsupported_numbers_final == []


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


# ----------------------------------------------------------------------------- client
def _client_with(monkeypatch, errors_by_key):
    """An LLM whose requests raise the given errors, one list per key, then succeed."""
    import types

    import ausbpa.llm.client as client_mod
    from ausbpa.llm.client import LLM

    monkeypatch.setattr(client_mod.time, "sleep", lambda s: sleeps.append(s))
    sleeps: list[float] = []
    monkeypatch.setenv("AUSBPA_FAKE_KEY", "k1")
    monkeypatch.setenv("AUSBPA_FAKE_KEYS", "k2")
    llm = LLM("gemini", use_cache=False)
    llm.spec = type(llm.spec)(llm.spec.base_url, "AUSBPA_FAKE_KEY", "m", 0.0)
    ok = types.SimpleNamespace(
        choices=[types.SimpleNamespace(message=types.SimpleNamespace(
            model_dump=lambda exclude_none=True: {"role": "assistant", "content": "ok"}))],
        usage=types.SimpleNamespace(prompt_tokens=3, completion_tokens=1))
    queues = [list(e) for e in errors_by_key]

    def create(**kwargs):
        q = queues[llm._key_index]
        if q:
            raise q.pop(0)
        return ok

    fake = types.SimpleNamespace(chat=types.SimpleNamespace(
        completions=types.SimpleNamespace(create=create)))
    monkeypatch.setattr(llm, "_get_client", lambda: fake)
    return llm, sleeps


def _http_error(cls, status, body):
    """An openai SDK status error, built from the SDK's own HTTP library (httpx2 in
    openai 3.x, httpx before that)."""
    try:
        import httpx2 as http
    except ImportError:  # older openai releases
        import httpx as http

    req = http.Request("POST", "https://example.invalid")
    return cls("error", response=http.Response(status, request=req), body=body)


def test_daily_quota_moves_to_the_next_key_without_waiting(monkeypatch):
    import openai

    daily = _http_error(openai.RateLimitError, 429, {"details": [
        {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]})
    llm, sleeps = _client_with(monkeypatch, [[daily], []])
    assert llm.chat([{"role": "user", "content": "hi"}]).content == "ok"
    assert llm._key_index == 1 and sleeps == []


def test_per_minute_limit_waits_for_the_suggested_delay(monkeypatch):
    import openai

    minute = _http_error(openai.RateLimitError, 429,
                         {"message": "Rate limit reached ... Please try again in 5.1s."})
    llm, sleeps = _client_with(monkeypatch, [[minute], []])
    assert llm.chat([{"role": "user", "content": "hi"}]).content == "ok"
    assert llm._key_index == 0 and sleeps == [5.1]


def test_rejected_requests_count_as_calls(monkeypatch):
    import openai

    from ausbpa.llm import ToolCallRejected

    bad = _http_error(openai.BadRequestError, 400, {"code": "tool_use_failed"})
    llm, _ = _client_with(monkeypatch, [[bad]])
    try:
        llm.chat([{"role": "user", "content": "hi"}])
    except ToolCallRejected:
        pass
    assert llm.usage.calls == 1 and llm.usage.rejected_calls == 1


def test_reviewer_checks_prefixed_and_named_small_numbers():
    assert unsupported_numbers("a 3-storey office in zone 5", set()) == []
    assert unsupported_numbers("roof R5 and EUI 8", set()) == [5.0, 8.0]
    assert unsupported_numbers("heat pump COP 5", set()) == [5.0]
    assert unsupported_numbers("roof R5", {5.0}) == []


def test_non_compliant_verdict_needs_its_failed_clauses():
    from ausbpa.agent.reviewer import field_issues

    checks = {"overall": "fail", "checks": [{"clause": "J4D4(1)", "status": "fail"}]}
    issues = field_issues({"ncc_fabric_compliant": False}, [{"ok": True, "ncc_compliance": checks}])
    assert issues == ["ncc_fabric_compliant is false, but failed_clauses is missing"]


def test_reviewer_tie_tolerance_matches_the_benchmark():
    from ausbpa.agent.reviewer import field_issues
    from ausbpa.retrofit import NEAR_TIE

    ranked = [{"measure": "led_lighting", "saving_kwh": 100.0},
              {"measure": "cool_roof", "saving_kwh": 100.0 * NEAR_TIE + 0.5}]
    assert field_issues({"best_retrofit": "cool_roof"}, [{"ok": True, "retrofits": ranked}]) == []


def test_cache_is_bypassed_only_for_the_resampled_request():
    """After a nudge, later calls must still use the cache (replays cost no quota)."""
    llm = FakeLLM([[assess_call(RAW_SPEC)], [], [assess_call(RAW_SPEC)],
                   [("final_answer", {"status": "answered", "message": "Fails J4D4(1)."})]])
    run(TASK, llm)
    assert getattr(llm, "refreshes", 0) == 0  # nudged, but never resampled
    llm = FakeLLM([[assess_call(RAW_SPEC)], [], [],
                   [("final_answer", {"status": "answered", "message": "Fails J4D4(1)."})]])
    run(TASK, llm)
    assert llm.refreshes == 1  # exactly the one resample


def test_rescore_sees_plain_text_answers():
    import inspect

    import ausbpa.agent.loop as loop_module
    from ausbpa.bench.rescore import NUDGE_PREFIX, _finals

    # the prefix must still match the nudge message the loop sends
    assert NUDGE_PREFIX in inspect.getsource(loop_module)
    transcript = [{"role": "user", "content": "task"},
                  {"role": "assistant", "content": "thinking out loud"},  # before nudge
                  {"role": "user", "content": NUDGE_PREFIX + ", with ..."},
                  {"role": "assistant", "content": "The EUI is 77 kWh/m2."}]
    finals = _finals(transcript)
    assert [a["message"] for a, _ in finals] == ["The EUI is 77 kWh/m2."]
