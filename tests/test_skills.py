from v2.skills import find_skills, extract_jd_skills, canonicalize


def test_aliases_map_to_canonical():
    assert find_skills("We use HuggingFace and NextJS on k8s") == {"Hugging Face", "Next.js", "Kubernetes"}


def test_generic_words_are_not_skills():
    assert find_skills("AI training and testing in a hybrid setup") == set()


def test_no_substring_false_positive():
    assert "Java" not in find_skills("strong JavaScript skills")
    assert "SAP" not in find_skills("ping us on WhatsApp")


def test_title_and_must_have_are_core():
    jd = "Senior LangGraph Engineer\nMust have: RAG, Kafka\nGood to have: Tableau"
    r = extract_jd_skills(jd, title="Senior LangGraph Engineer")
    assert r.core == {"LangGraph", "RAG", "Kafka"}
    assert r.weights["Kafka"] == 3 and r.weights["Tableau"] == 0.5


def test_llm_core_merged():
    r = extract_jd_skills("Python and Airflow role", llm_core=["airflow"])
    assert "Airflow" in r.core


def test_core_fallback_top5_without_sections():
    r = extract_jd_skills("Python FastAPI Docker AWS Kafka Airflow Terraform")
    assert len(r.core) == 5


def test_canonicalize():
    assert canonicalize("sklearn") == "scikit-learn"
    assert canonicalize("nonsense-skill") is None


def test_appendix_and_docx_skills_present():
    for s in ["MLOps", "TypeScript", "Kubernetes", "Bedrock", "Java", "Terraform", "Copilot Studio",
              "Computer Vision", "Pinecone", "Airflow", "dbt", "Semantic Kernel", "AutoGen", "OCR",
              "Voice AI", "Django", "Gemini", "Langfuse", "BigQuery", "LangSmith", "A2A", "Kafka",
              "Power Apps", "LightFM", "Recommender Systems", "NLP", "Anomaly Detection"]:
        assert canonicalize(s) == s, s
    assert find_skills("C++ and CI/CD with a2a, next.js") >= {"C++", "CI/CD", "A2A", "Next.js"}


def test_r_not_matched_bare():
    assert "R" not in find_skills("R&D team")
    assert canonicalize("R") == "R"
    assert "R" in find_skills("experience with R programming")


def test_common_words_not_skills():
    assert find_skills("react quickly to a spark of interest") == set()
    assert find_skills("swift ray of hive activity, beam of light") == set()


def test_chatbot_not_voice_ai():
    assert "Voice AI" not in find_skills("conversational ai chatbot")


def test_prose_plus_is_not_header():
    r = extract_jd_skills("Python plus Docker experience")
    assert r.weights == {"Python": 1, "Docker": 1}


def test_other_header_resets_multiplier():
    r = extract_jd_skills("Must have:\nPython\nResponsibilities:\nDocker pipelines")
    assert r.weights["Python"] == 3 and r.weights["Docker"] == 1


def test_qualified_aliases_still_match():
    assert find_skills("apache spark, ray serve, reactjs, aws lambda") >= {"Spark", "Ray", "React", "Lambda"}


def test_case_sensitive_aliases():
    assert find_skills("Experience with Spark and React") == {"Spark", "React"}
    assert find_skills("react quickly to a spark of interest") == set()
    assert find_skills("Spark, Databricks; Hive and Helm") >= {"Spark", "Databricks", "Hadoop", "Kubernetes"}
    assert canonicalize("spark") == "Spark" and canonicalize("Hive") == "Hadoop"
