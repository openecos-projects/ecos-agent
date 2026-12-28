from subprocess import CompletedProcess

from ecos_agent.adapters.ecc_frontend.capabilities import operations


def test_only_advertise_supported_frontend_options(monkeypatch):
    help_text = {
        (): "check project\nrun flow\nreport inspect",
        ("report",): "qor report\nfailure explain",
        ("check",): "--step TEXT Check a target such as review.cdc",
        ("run",): "--only TEXT Run review.timing",
    }

    def run(argv, **kwargs):
        assert argv[-1] == "--help"
        return CompletedProcess(argv, 0, help_text[tuple(argv[1:-1])], "")

    monkeypatch.setattr("ecos_agent.adapters.ecc_frontend.capabilities.run_bounded", run)
    assert set(operations("ecc-fe")) == {
        "check",
        "run",
        "report",
        "report.qor",
        "report.failure",
        "check.step",
        "check.step.review",
        "run.only",
        "run.only.review",
    }
    help_text.update({("check",): "", ("report",): "qor report", ("run",): "--only TEXT"})
    assert operations("ecc-fe") == ["check", "run", "report", "report.qor", "run.only"]
