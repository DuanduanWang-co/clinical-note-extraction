from app.schema import Extraction

ITEM = '{"category": "allergy", "name": "x", "detail": %s, "status": "present", "evidence": "x"}'


def test_null_detail_becomes_empty():
    result = Extraction.model_validate_json('{"items": [%s]}' % (ITEM % "null"))
    assert result.items[0].detail == ""


def test_detail_text_is_kept():
    result = Extraction.model_validate_json('{"items": [%s]}' % (ITEM % '"5mg"'))
    assert result.items[0].detail == "5mg"
