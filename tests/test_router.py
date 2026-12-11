from v2.router import route
from v2.skills import JDSkills

IDX = {"Latest.docx": {"Python", "RAG", "LangGraph", "Azure AI Search"},
       "REC.pdf": {"Python", "LightFM", "Recommender Systems"},
       "ANM.pdf": {"Python", "NLP", "Anomaly Detection"}}


def test_specialist_wins_on_core():
    jd = JDSkills({"LightFM": 3, "Recommender Systems": 3, "Python": 1}, {"LightFM", "Recommender Systems"})
    assert route(jd, IDX, "Latest.docx").file == "REC.pdf"


def test_nlp_rag_post_stays_on_latest():  # regression for v1 'nlp' -> ANM
    jd = JDSkills({"RAG": 3, "LangGraph": 3, "NLP": 1}, {"RAG", "LangGraph"})
    assert route(jd, IDX, "Latest.docx").file == "Latest.docx"


def test_tie_prefers_latest():
    jd = JDSkills({"Python": 3}, {"Python"})
    assert route(jd, IDX, "Latest.docx").file == "Latest.docx"


def test_missing_core_and_reason():
    jd = JDSkills({"RAG": 3, "Kafka": 3}, {"RAG", "Kafka"})
    r = route(jd, IDX, "Latest.docx")
    assert r.missing_core == ["Kafka"] and "core 1/2 (missing: Kafka)" in r.reason


def test_old_pick_reproduces_v1_bug():
    from v2.backtest import old_pick
    m = {"anomaly,nlp": "ANM.pdf", "training": "FT.pdf"}
    assert old_pick("NLP and RAG engineer", m, "D.pdf") == "ANM.pdf"
