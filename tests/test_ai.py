from app.aitoearn import normalize_tags, normalize_title_options, parse_ai_json


def test_parse_json_inside_fence():
    result = parse_ai_json(
        '```json\n{"title":"Hola","body":"Texto","tags":["#Mexico"]}\n```'
    )
    assert result["title"] == "Hola"
    assert result["tags"] == ["#Mexico"]


def test_parse_json_surrounded_by_explanation():
    result = parse_ai_json('结果如下：{"title":"Vamos","tags":[]}。')
    assert result["title"] == "Vamos"


def test_normalize_tags_deduplicates_and_prefixes():
    assert normalize_tags(["Mexico", "#Mexico", "foto y video"]) == [
        "#Mexico",
        "#fotoyvideo",
    ]


def test_normalize_title_options_deduplicates():
    assert normalize_title_options(["Uno", "Dos", " Uno ", ""]) == ["Uno", "Dos"]

