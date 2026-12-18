"""Settings come from the environment, so a knob changes without code."""

from homebox_alexa.config import Settings


def test_defaults_match_the_spec():
    s = Settings(_env_file=None)
    assert (s.first_wait_s, s.followup_wait_s, s.job_budget_s) == (5.5, 5.5, 120.0)
    assert s.llm_model == "custom:qwen2.5:7b"
    assert s.progressive_response is True and s.verify_requests is True


def test_knobs_are_read_from_the_environment(monkeypatch):
    env = {
        "LLM_MODEL": "auto:fast",
        "FIRST_WAIT_S": "4",
        "FOLLOWUP_WAIT_S": "3",
        "JOB_BUDGET_S": "60",
        "HOMEBOX_URL": "http://hb:3100",
        "LIST_LIMIT": "5",
        "PROGRESSIVE_AFTER_S": "0.5",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    s = Settings(_env_file=None)

    assert (s.llm_model, s.first_wait_s, s.followup_wait_s, s.job_budget_s) == (
        "auto:fast",
        4,
        3,
        60,
    )
    assert (s.homebox_url, s.list_limit) == ("http://hb:3100", 5)
    assert s.progressive_after_s == 0.5


def test_one_moment_waits_for_a_slow_model_by_default():
    assert Settings(_env_file=None).progressive_after_s == 1.5
