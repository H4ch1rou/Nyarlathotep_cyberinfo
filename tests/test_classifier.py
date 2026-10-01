import pytest

from app.classify.classifier import Classifier, extract_cves
from app.classify.rules import compile_rules, fold, keyword_pattern, load_rules

KEV = {"CVE-2024-3400", "CVE-2021-44228"}


@pytest.fixture(scope="module")
def clf():
    return Classifier(load_rules(), KEV.__contains__)


def classify(clf, title, summary="", source_type="news", region="global"):
    return clf.classify(title, summary, source_type, region)


# --- CVEs --------------------------------------------------------------------------------------
def test_extract_cves_regex():
    text = (
        "Fixes CVE-2024-3400, cve-2023-12345 and CVE-2024-3400 again; not CVE-24-1 nor CVE-2024-12"
    )
    assert extract_cves(text) == ["CVE-2024-3400", "CVE-2023-12345"]


def test_extract_cves_typographic_dashes():
    assert extract_cves("Parche para CVE‑2025‑12345") == ["CVE-2025-12345"]


# --- Categorías --------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("LockBit ransomware hits hospital", "ransomware"),
        ("Nuevo ataque de ransomware contra municipio", "ransomware"),
        ("Critical vulnerability in Cisco IOS XE", "vulnerabilidad"),
        ("Múltiples vulnerabilidades en Entradium", "vulnerabilidad"),
        ("Retailer confirms data breach affecting millions", "filtracion-datos"),
        ("Filtración de datos en aseguradora", "filtracion-datos"),
        ("APT29 targets diplomats with new loader", "apt"),
        ("Volt Typhoon pre-positioning in US utilities", "apt"),
        ("Grupo patrocinado por el estado espía a gobiernos", "apt"),
        ("New infostealer spreads via fake updates", "malware"),
        ("Troyano bancario apunta a usuarios", "malware"),
        ("Phishing campaign abuses Booking.com", "phishing"),
        ("Movistar - Campaña Fraudulenta", "phishing"),
        ("Malicious npm packages steal tokens", "cadena-suministro"),
        ("Ataque a la cadena de suministro de software", "cadena-suministro"),
        ("Misconfigured AWS S3 buckets expose records", "cloud"),
        ("Siemens SCADA flaw threatens industrial control systems", "ics-ot"),
        ("Android spyware found on Google Play", "movil"),
        ("Prompt injection in AI agents", "ia"),
        ("Gobierno usa inteligencia artificial para detectar fraudes", "ia"),
        ("EU adopts NIS2 implementing regulation", "politica"),
        ("Europol arrests members of cybercrime ring", "cibercrimen"),
        ("Detenido en Madrid un ciberdelincuente", "cibercrimen"),
    ],
)
def test_categories(clf, title, expected):
    assert expected in classify(clf, title).categories


def test_multiple_categories(clf):
    cats = classify(clf, "Ransomware gang exploits zero-day in cloud backup software").categories
    assert {"ransomware", "vulnerabilidad", "cloud"} <= set(cats)


def test_general_when_no_match(clf):
    assert classify(clf, "Conference schedule announced", "Speakers list").categories == ["general"]


@pytest.mark.parametrize(
    "title",
    [
        "Pirate radio station returns",  # 'rat' no debe coincidir dentro de 'pirate'
        "Strategic planning for 2027",  # 'rat' tampoco dentro de 'strategic'
        "Aptitude tests for engineers",  # 'apt' no dentro de 'aptitude'
    ],
)
def test_word_boundaries(clf, title):
    cats = classify(clf, title).categories
    assert "malware" not in cats and "apt" not in cats


def test_case_and_accent_insensitive(clf):
    assert "vulnerabilidad" in classify(clf, "VULNERABILIDAD CRITICA EN WORDPRESS").categories
    assert classify(clf, "Vulnerabilidad explotada ACTIVAMENTE").criticality == "critical"
    assert classify(clf, "vulnerabilidad explotada activamente").criticality == "critical"


def test_cve_implies_vulnerability_category(clf):
    assert "vulnerabilidad" in classify(clf, "Advisory", "Details for CVE-2026-0001").categories


# --- Criticidad --------------------------------------------------------------------------------
def test_critical_when_cve_in_kev(clf):
    r = classify(clf, "PAN-OS issue CVE-2024-3400 discussed")
    assert r.criticality == "critical" and r.in_kev


@pytest.mark.parametrize(
    "title",
    [
        "Chrome zero-day patched",
        "Chrome zero day patched",
        "Apple fixes 0-day",
        "Flaw actively exploited in the wild",
        "Fallo explotado activamente en Fortinet",
        "Vulnerabilidad de día cero en Chrome",
    ],
)
def test_critical_terms(clf, title):
    assert classify(clf, title).criticality == "critical"


def test_high_when_cve_not_in_kev(clf):
    r = classify(clf, "Bug fixed", "Tracked as CVE-2026-99999")
    assert r.criticality == "high" and not r.in_kev


def test_high_for_official_alerts(clf):
    assert classify(clf, "Weekly bulletin", source_type="official_alert").criticality == "high"


@pytest.mark.parametrize(
    "title", ["Critical update for Exchange", "RCE in router firmware", "Emergency patch issued"]
)
def test_high_terms(clf, title):
    assert classify(clf, title).criticality == "high"


def test_normal_otherwise(clf):
    assert classify(clf, "Interview with a CISO about budgets").criticality == "normal"


# --- Región ------------------------------------------------------------------------------------
def test_region_from_source(clf):
    assert classify(clf, "Generic news", region="es").region == "es"
    assert classify(clf, "Alerta", region="chile", source_type="official_alert").region == "chile"


@pytest.mark.parametrize(
    ("title", "region"),
    [
        ("Ransomware attack on Chilean bank", "chile"),
        ("Ataque a municipio de Santiago", "chile"),
        ("El CSIRT Nacional emitió una alerta", "chile"),
        ("Phishing wave targets Brazil and Mexico", "latam"),
        ("Campaña en Latinoamérica usa troyanos", "latam"),
        ("Ataque en Perú", "latam"),
    ],
)
def test_region_detection(clf, title, region):
    assert classify(clf, title).region == region


def test_latam_source_refined_to_chile_but_not_downgraded(clf):
    assert classify(clf, "Ataque en Chile", region="latam").region == "chile"
    assert classify(clf, "Nota general", region="latam").region == "latam"


# --- Motor de reglas ---------------------------------------------------------------------------
def test_keyword_pattern_features():
    import re

    assert re.search(keyword_pattern("zero-day*"), "zero days")
    assert re.search(keyword_pattern("vulnerabilit*"), "vulnerabilities")
    assert not re.search(keyword_pattern("ics"), "physics")
    assert re.search(keyword_pattern(r"re:\bapt\s?\d+"), "apt 41")


def test_custom_rules_file():
    rules = compile_rules(
        {
            "categories": [{"slug": "test", "name": "Test", "keywords": ["foo*"]}],
            "criticality": {"critical_terms": ["boom"], "high_terms": []},
        }
    )
    clf = Classifier(rules, lambda _: False)
    r = clf.classify("Foobar boom", "", "news", "global")
    assert r.categories == ["test"] and r.criticality == "critical"


def test_fold():
    assert fold("Explotación ÁÉÍÓÚ ñ") == "explotacion aeiou n"
