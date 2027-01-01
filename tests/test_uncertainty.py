import pytest

from app.schema import Item
from app.services.uncertainty import is_uncertain, mark_suspected


@pytest.mark.parametrize("name, evidence", [
    ("sarcoidosis", "Possible sarcoidosis."),
    ("sarcoidosis", "a presumptive diagnosis of pulmonary sarcoidosis"),
    ("lung abscess", "Imaging was suspicious for a lung abscess"),
    ("pneumonia", "probable sepsis or pneumonia"),
    ("sarcoidosis", "Sarcoidosis was initially suspected"),
    ("sarcoidosis", "sarcoidosis could not be excluded"),
    ("sarcoidosis", "he was suspected of having sarcoidosis"),
    ("sarcoidosis", "the presumed diagnosis was sarcoidosis"),
    ("deep vein thrombosis", "Deep vein thrombosis (DVT) was suspected"),
    ("sarcoidosis", "suspected sarcoidosis, not confirmed by biopsy"),
    ("sarcoidosis", "nodules suggestive of pulmonary sarcoidosis"),
    ("sarcoidosis", "a mass concerning for sarcoidosis"),
    ("sarcoidosis", "a provisional diagnosis of sarcoidosis was made"),
    ("sarcoidosis", "lung disease presumed to be due to sarcoidosis"),
    ("sarcoidosis", "the diagnosis of sarcoidosis was considered"),
    ("lymphoma", "The differential diagnosis included infection, sarcoidosis, and lymphoma."),
    ("dermoid cyst", "Differential diagnosis of a neck mass included lipoma, lymph node and dermoid cyst"),
    ("pneumonia", "Opacity could represent pneumonia"),
    ("pneumonia", "This may be early pneumonia"),
    ("pneumonia", "worrisome for pneumonia"),
    ("pneumonia", "r/o pneumonia"),
    ("pneumonia", "cannot rule out pneumonia"),
    ("pneumonia", "Hypoxia likely due to pneumonia"),
    ("pneumonia", "likely bronchitis or pneumonia"),
    ("pneumonia", "Edema vs. pneumonia"),
    ("pneumonia", "Pneumonia vs edema"),
    ("pneumonia", "?pneumonia"),
])
def test_uncertain(name, evidence):
    assert is_uncertain(name, evidence)


@pytest.mark.parametrize("name, evidence", [
    ("sarcoidosis", "She was diagnosed with sarcoidosis"),
    ("sarcoidosis", "Suspected sarcoidosis was confirmed by biopsy"),
    ("diabetes", "suspected infection in a patient with diabetes"),
    ("diabetes", "a possible complication of diabetes"),
    ("diabetes", "He may be discharged. Diabetes is stable"),
    ("diabetes", "He may have surgery for diabetes"),
    ("diabetes", "Any chest pain? No, but diabetes was noted"),
    ("diabetes", "Surgery was not possible. Diabetes was treated"),
    ("sarcoidosis", "other causes in the differential diagnosis of sarcoidosis"),
    ("sarcoidosis", "unlikely sarcoidosis"),
    ("sarcoidosis", "not suggestive of sarcoidosis"),
    ("sarcoidosis", "sarcoidosis was considered the cause of death"),
    ("diabetes", "The differential diagnosis included sepsis. He had diabetes"),
    ("diabetes", "The differential diagnosis included sepsis, but he was treated for diabetes"),
    ("", "possible"),
])
def test_not_uncertain(name, evidence):
    assert not is_uncertain(name, evidence)


@pytest.mark.parametrize("category, status, expected", [
    ("diagnosis", "present", "suspected"),
    ("diagnosis", "history", "suspected"),
    ("diagnosis", "negated", "negated"),
    ("diagnosis", "family", "family"),
    ("abnormal_finding", "present", "present"),
])
def test_only_present_or_past_diagnoses_change(category, status, expected):
    item = Item(category=category, name="sepsis", status=status, evidence="possible sepsis")
    assert mark_suspected(item) == item.model_copy(update={"status": expected})
