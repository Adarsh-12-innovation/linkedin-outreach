from pathlib import Path
from types import SimpleNamespace

from v2.publish import REPO_ROOT, link_for, publish_variant, resume_url
from v2.tailor import TailorDecision

P = "https://x/raw/main/"


def test_resume_url_plain_and_space():
    assert resume_url("Adarsh Bansal_CV_2026.pdf", P) == P + "Adarsh%20Bansal_CV_2026.pdf"


def test_resume_url_generated_keeps_slashes_and_backslashes():
    assert resume_url("resumes/generated/a b.docx", P) == P + "resumes/generated/a%20b.docx"
    assert resume_url(r"resumes\generated\a.docx", P) == P + "resumes/generated/a.docx"


def test_resume_url_absolute():
    p = REPO_ROOT / "resumes" / "generated" / "v1.docx"
    assert resume_url(str(p), P) == P + "resumes/generated/v1.docx"


def _fake(push_rc=0, commit_rc=0, commit_out="", log=None, add_rc=0, branch="main", cat_rc=0):
    def run(cmd, **kw):
        if log is not None:
            log.append((cmd, kw))
        rc = {"rev-parse": 0, "add": add_rc, "commit": commit_rc, "push": push_rc, "cat-file": cat_rc}.get(cmd[1], 0)
        out = branch if cmd[1] == "rev-parse" else (commit_out if cmd[1] == "commit" else "")
        return SimpleNamespace(returncode=rc, stdout=out, stderr="")
    return run


def test_publish_push_fail():
    assert publish_variant(Path("resumes/generated/a.docx"), run=_fake(push_rc=1)) is False


def test_publish_success_and_commands(monkeypatch):
    monkeypatch.setattr("v2.publish.REPO_ROOT", REPO_ROOT)
    log = []
    assert publish_variant(Path("resumes/generated/a.docx"), run=_fake(log=log)) is True
    cmds = [c[0][1] for c in log]
    assert cmds == ["rev-parse", "add", "commit", "push", "cat-file"]
    commit = log[2][0]
    assert commit[:4] == ["git", "commit", "-m", "add resume variant a.docx"]
    assert commit[4] == "--" and commit[5:] == log[1][0][2:]  # commits only its own paths
    assert log[3][0] == ["git", "push", "origin", "HEAD"]
    assert all(k["cwd"] == REPO_ROOT and k["capture_output"] and k["text"] for _, k in log)


def test_publish_index_added_only_if_exists(tmp_path, monkeypatch):
    monkeypatch.setattr("v2.publish.REPO_ROOT", tmp_path)
    log = []
    publish_variant(Path("resumes/generated/a.docx"), run=_fake(log=log))
    assert log[1][0] == ["git", "add", "resumes/generated/a.docx"]
    (tmp_path / "resumes" / "generated").mkdir(parents=True)
    (tmp_path / "resumes" / "generated" / "index.json").write_text("{}")
    log.clear()
    publish_variant(Path("resumes/generated/a.docx"), run=_fake(log=log))
    assert log[1][0][-1] == "resumes/generated/index.json"


def test_publish_nothing_to_commit_still_pushes():
    log = []
    ok = publish_variant(Path("resumes/generated/a.docx"),
                         run=_fake(commit_rc=1, commit_out="nothing to commit, working tree clean", log=log))
    assert ok is True and "push" in [c[0][1] for c in log]


def test_publish_add_fail_false_no_push():
    log = []
    assert publish_variant(Path("a.docx"), run=_fake(add_rc=128, log=log)) is False
    assert "push" not in [c[0][1] for c in log]


def test_publish_real_commit_failure_false_no_push():
    log = []
    assert publish_variant(Path("a.docx"), run=_fake(commit_rc=1, commit_out="hook failed", log=log)) is False
    assert "push" not in [c[0][1] for c in log]


def test_publish_file_not_in_head_false():
    assert publish_variant(Path("a.docx"), run=_fake(cat_rc=128)) is False


def test_publish_wrong_branch_no_push():
    log = []
    assert publish_variant(Path("a.docx"), run=_fake(branch="feature/outreach-v2", log=log)) is False
    assert [c[0][1] for c in log] == ["rev-parse"]


def test_publish_exception_false():
    def run(cmd, **kw):
        raise FileNotFoundError("git")
    assert publish_variant(Path("a.docx"), run=run) is False


def test_link_for():
    latest = "Latest.docx"
    create = TailorDecision("create", "resumes/generated/v.docx")
    assert link_for(create, latest, P, False) == (P + "Latest.docx", "Latest.docx")
    assert link_for(create, latest, P, True) == (P + "resumes/generated/v.docx", "resumes/generated/v.docx")
    reuse = TailorDecision("reuse", "resumes/generated/v.docx")
    assert link_for(reuse, latest, P, False)[1] == "resumes/generated/v.docx"
    use = TailorDecision("use", "CV.pdf")
    assert link_for(use, latest, P, False) == (P + "CV.pdf", "CV.pdf")


def test_publish_push_fail_after_commit_undoes_commit():
    log = []
    assert publish_variant(Path("resumes/generated/a.docx"), run=_fake(push_rc=1, log=log)) is False
    cmds = [c[0] for c in log]
    assert ["git", "reset", "--soft", "HEAD~1"] in cmds
    unstage = [c for c in cmds if c[1:3] == ["reset", "-q"]]
    assert unstage and "resumes/generated/a.docx" in unstage[0]  # index.json may be unstaged too
    assert cmds.index(["git", "reset", "--soft", "HEAD~1"]) < cmds.index(unstage[0])


def test_publish_push_fail_with_nothing_to_commit_does_not_reset():
    log = []
    assert publish_variant(Path("resumes/generated/a.docx"),
                           run=_fake(push_rc=1, commit_rc=1, commit_out="nothing to commit", log=log)) is False
    assert not any(c[0][1] == "reset" for c in log)


def test_link_for_unpublished_create_falls_back_to_base():
    from v2.tailor import TailorDecision
    P = "https://x/raw/main/"
    d = TailorDecision("create", "Conv.docx", ["Kafka"], [], "Conv.docx")
    assert link_for(d, "Latest.docx", P, False) == (P + "Conv.docx", "Conv.docx")


def test_resume_url_resumes_dir_quotes_spaces():
    assert resume_url("resumes/X Y.pdf", P) == P + "resumes/X%20Y.pdf"
    assert resume_url(REPO_ROOT / "resumes" / "X Y.pdf", P) == P + "resumes/X%20Y.pdf"
