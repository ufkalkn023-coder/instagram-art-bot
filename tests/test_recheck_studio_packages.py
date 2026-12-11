"""Script recheck of Studio packages: every selected package, errors reported, nothing approved."""
import scripts.studio as studio_cli
from scripts import recheck_studio_packages as rsp


class _Service:
    def __init__(self):
        self.manifests = {"a": {"status": "draft"}, "b": {"status": "approved", "publish_gate": {"passed": True}},
                          "c": {"status": "rejected"}, "d": {"status": "draft"}}
        self.rechecked = []

    def list_packages(self):
        return [{"id": k, "status": v["status"]} for k, v in self.manifests.items()]

    def load_manifest(self, pid):
        return dict(self.manifests[pid])

    def recheck_package(self, pid):
        if pid == "d":
            raise RuntimeError("broken slides")
        self.rechecked.append(pid)
        self.manifests[pid]["publish_gate"] = {"passed": False, "blocking_statuses": ["awaiting_model"]} \
            if pid == "a" else {"passed": True}


def test_recheck_covers_selected_statuses_and_reports_errors(monkeypatch, tmp_path, capsys):
    service = _Service()
    monkeypatch.setattr(studio_cli, "build_studio_service", lambda args: service)
    out = tmp_path / "rows.json"
    assert rsp.main(["--json", str(out)]) == 1  # package d failed to recheck
    assert service.rechecked == ["a", "b"]  # the rejected package is skipped
    text = capsys.readouterr().out
    assert '"draft:awaiting_model": 1' in text and '"draft:error:RuntimeError": 1' in text
    assert all(m["status"] != "approved" or k == "b" for k, m in service.manifests.items())
