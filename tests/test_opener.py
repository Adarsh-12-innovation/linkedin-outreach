import json

from v2 import opener as op

RESUME = ("Docusign Data Scientist. Architected a multi-agent RAG framework using CrewAI, FastAPI and LiteLLM "
          "to automate test case generation from Jira user stories, reducing QA cycle time by 60%. "
          "Brane Enterprises: LangGraph ReAct agent with PostgreSQL and RAG, reducing lookup time by 40%.")
POST = "Remote contract: Agentic AI engineer to build LangGraph agents with tool calling for Acme Insurance."
GOOD = ("Your role centres on building LangGraph agents, which is what I did at Brane Enterprises, where my "
        "ReAct agent over PostgreSQL and RAG cut lookup time by 40%. At Docusign I also architected a "
        "multi-agent RAG framework with CrewAI and FastAPI.")


def test_good_opener_passes():
    assert op.validate(GOOD, RESUME, POST) is None


def test_rejects_invented_number_skill_name_and_banned_phrases():
    assert "numbers" in op.validate(GOOD.replace("40%", "70%"), RESUME, POST)
    assert "skills" in op.validate(GOOD + " I also used Kubernetes heavily there.", RESUME, POST)
    assert "unknown name" in op.validate(GOOD.replace("Brane Enterprises", "Brane Enterprises and Wipro"),
                                         RESUME, POST)
    assert "banned" in op.validate("I came across your post. " + GOOD, RESUME, POST)
    assert "banned" in op.validate(GOOD + " I bring 7 years to this.", RESUME, POST)
    assert "length" in op.validate("Short.", RESUME, POST)


def test_names_from_the_post_are_allowed():
    t = GOOD.replace("Your role centres", "For Acme Insurance, your role centres")
    assert op.validate(t, RESUME, POST) is None


def test_write_opener_parses_and_falls_back():
    good = op.write_opener(POST, "Agentic AI Engineer", RESUME, ["LangGraph"],
                           lambda p: json.dumps({"opener": GOOD}))
    assert good == GOOD
    assert op.write_opener(POST, None, RESUME, [], lambda p: "not json") is None
    assert op.write_opener(POST, None, RESUME, [], lambda p: json.dumps({"opener": GOOD + " Uses Kafka."})) is None
    assert op.write_opener(POST, None, RESUME, [], None) is None

    def boom(p):
        raise RuntimeError("down")
    assert op.write_opener(POST, None, RESUME, [], boom) is None


def test_prompt_has_rules_and_inputs():
    p = op.build_prompt(POST, "Agentic AI Engineer", RESUME, ["LangGraph", "RAG"])
    assert "ONLY facts in the resume" in p and "LangGraph, RAG" in p and POST in p and "Brane" in p
