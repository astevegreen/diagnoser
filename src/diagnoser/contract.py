"""The extraction contract: what a transcriber returns for one document (PLAN §3, §6 M1.2-M1.3).

Gemini only transcribes and structures (PLAN §4.6): every value is copied as
printed, as a string, and nothing is interpreted. Checks, flags against the
ranges and normalization happen afterwards, in code (`extract`, M1.2). The
schemas forbid extra keys, so a reply that drifts from the contract fails
validation instead of slipping a field past review.

`PROMPT_VERSION` names the prompt and the schema together. Change either and
bump it: extractions are cached by file hash and prompt version, so a bump
re-extracts on the next run and an unchanged pair never pays twice.
`tests/test_contract.py` pins a hash of both, so a change can't land unbumped.
"""

from __future__ import annotations

import hashlib
import json

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

PROMPT_VERSION = "extract-8"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LabRow(_Strict):
    page: int = Field(ge=1, description="1-based page number the row is printed on")
    analyte: str = Field(description="the test name exactly as printed")
    value: str = Field(description="the result exactly as printed, including any < or > sign")
    unit: str | None = Field(default=None, description="the unit as printed")
    ref_range: str | None = Field(default=None, description="the reference range exactly as printed")
    flag: str | None = Field(default=None, description="an H, L or other flag printed beside the result")
    collected_at: str | None = Field(default=None, description="the collection date or time as printed")
    specimen: str | None = None


_KIND = ("body_composition (fat, lean mass, weight, metabolic rate), bone_density (bone mineral content or density, T-score, Z-score), "
         "microbiome (gut bacteria), imaging (a size or count measured on an image), vital_sign (blood pressure, pulse, temperature, "
         "breathing rate, oxygen saturation, height or weight taken at a visit or at home), heart_test (ECG intervals, ejection fraction, "
         "a heart monitor's or a stress test's numbers), lung_test (FEV1, FVC, DLCO), sleep_test (apnea index, sleep stages), nerve_test "
         "(nerve conduction speed, amplitude, latency), hearing_test (audiogram thresholds, speech scores), eye_test (eye pressure, "
         "visual acuity, refraction, nerve layer thickness), eeg_test (background rhythm frequency, amplitude), allergy_skin_test (prick, "
         "intradermal or patch test, one item per allergen; never a blood test), bladder_test (urodynamics, flow rate, detrusor pressure, capacity, "
         "residual measured there), gut_test (esophageal or anorectal manometry, acid exposure, gastric emptying, transit, hydrogen or methane breath "
         "test), balance_test (caloric weakness, vHIT gain, VEMP, rotary chair, posturography) or other")
_SITE = ("the body region, spine level, organ, ear, eye, nerve, electrode, sphincter or ear canal measured, as lumbar spine L1-L4, left arm, "
         "right kidney, right ear or lower esophageal sphincter")
_SECTION = ("the heading or level a microbiome row is listed under, as phylum, genus or Diversity; for any test (a kind ending in _test), "
            "what the value was measured under, as post-bronchodilator, % predicted, REM, air conduction, prick, wheal, voiding, upright, 4 h or warm")
_SETTING = "for a vital sign only: clinic or home, when the document says where it was taken; otherwise leave it out"
_POSITION = "for a vital sign only: the body position, as seated or standing"
_VACCINE = "the vaccine's name exactly as {}"
_VACCINE_STATUS = "given only when the document says it was given, as a vaccination record does by listing the dose with its date; not_given when it was refused, declined, deferred or otherwise not given"
_GIVEN_AT = "the date it was given, only for a dose that was given, exactly as {}: a year alone stays a year"
_DOSE = "the dose number or place in the series as {}, as 2 of 3 or booster"
_WHERE = "the clinic, pharmacy or place it was given, as {}; never a person"
_PROCEDURE = "the procedure's name exactly as {}"
_PROCEDURE_STATUS = ("done only when the document says it was done, as a report of it or a surgical history does; planned when it is scheduled, ordered, recommended or considered; "
                     "not_done when it was refused, cancelled, put off or not done")
_DONE_AT = "the date it was done, only for a procedure that was done, exactly as {}: a year alone stays a year"
_SIDE = "the side of the body, as {}"
_OUTCOME = "how it ended, with any complication, as {}"
_SPECIMEN = "for tissue sent to pathology: the specimen as {}"
_DIAGNOSIS = "the pathology diagnosis as {}"
_GRADE = "the grade or stage as {}"
_MARGIN = "what is said of the margins, as {}"
_RELATION = ("who in the family, by relation only and in English, as mother, father, sister, maternal grandmother or half brother; family when the document "
             "names no one relative; never a name")
_FAMILY_CONDITION = "the relative's illness, exactly as {}, without the relation"
_FAMILY_STATUS = "present when the relative has or had it; absent when the document says the relative, or the family, doesn't have it"
_ONSET_AGE = "the relative's age when it began or was found, as {}, as 52 or 40s; an age, never a date or a year"
_DEATH_AGE = "the relative's age at death, as {}, only when this illness was the cause; an age, never a date or a year"
_FAMILY_DETAIL = "anything else {} about this illness in this relative, as its type, side or treatment; never a name, a place or a date"
_INSTRUMENT = "the questionnaire's name exactly as {}, as PHQ-9, GAD-7, AUDIT-C or Oswestry Disability Index"
_SUBSCALE = "the part of the questionnaire this score is for, as {}; leave it out for the total"
_SCORE = "the score exactly as {}, without its maximum: 14 for 14/27; keep a % sign"
_SCORE_MAX = "the highest possible score, only when {} with this score or this questionnaire: 27 for 14/27"
_SEVERITY = "the severity words {} as this patient's result; never worked out from the score or from a key of score bands"
_ANSWERED_AT = "the date it was filled in, as {}"
_CULTURE = "the culture's name exactly as {}, as Urine culture or AFB culture"
_CULTURED = "the sample it was grown from, with its source, as {}"
_ORGANISM = "the organism's name exactly as {}; leave it out when none grew or none is named"
_ISOLATE = "the number or letter the document gives this organism, as {}, as 1 or A"
_CULTURE_RESULT = "what the culture says in words, as {}, as No growth after 5 days, Mixed flora or Preliminary; without the organism and the amount"
_GROWTH = "the amount that grew, as {}, as >100,000 CFU/mL or heavy"
_TESTED = "the organism this antibiotic was tested against, as {} in the culture's result; on every row, taken from the heading or the column the row stands under"
_ANTIBIOTIC = "the antibiotic's name exactly as {}"
_MIC = "the MIC or the zone size exactly as {}, with any <, > or = sign, as <=0.25"
_SUSCEPTIBLE = "the result exactly as {}, as S, I, R, SDD, NS or Susceptible; never worked out from the value"
_SUSCEPTIBILITY_METHOD = "how it was tested, only when {}, as MIC, disk diffusion or Etest"
_CONDITION = "a diagnosis a clinician made, exactly as {}; one that is only possible, probable or suspected is an ideas item"
_CERTAINTY = "suspected when the document says the allergy is only possible or suspected; otherwise leave it out"
_IDEA_KIND = ("cause (what might explain a symptom or a result), test (one somebody thinks the patient should have), treatment (one somebody thinks "
              "the patient should try, supplements and diets included) or allergy (one only an AI suggested)")
_IDEA = "the cause, test, treatment or allergen alone, as {}, without words such as possible or ask about"
_RAISED_BY = ("who raised it: clinician, self (the patient), ai (a chatbot or an assistant), web (a site, a search, a video or an article) or "
              "other_person (a friend, a relative, a forum)")
_RULED_OUT_BY = "who ruled it out, only when the document says somebody did"
_IDEA_DETAIL = "the reason given for it or against it, as {}, in a few words; never a person's name"
_SYMPTOM = "the symptom as {}, in a few words, as tingling in both feet"
_BODY_SITE = "where in the body, as {}"
_SYMPTOM_ONSET = "when it began, exactly as {}: a year alone stays a year"
_SYMPTOM_ENDED = "when it stopped, exactly as {}, only when the document says it did"
_COURSE = "how it has gone since, as {}, as worse at night, comes and goes or getting better"
_TRIGGERS = "what brings it on or makes it worse, as {}"
_RELIEF = "what eases it, as {}"
_TRIED = "what was tried for it and how that went, as {}"
_SYMPTOM_STATUS = "active when the document says it is still there, resolved when it says it is gone; otherwise unknown"
_SYMPTOM_DETAIL = "anything else {} about it, in a few words; never a guess at its cause, and never a person's name"
_METHOD = "the device or technique that measured it, wherever the report names it, as DXA or air displacement plethysmography"


class MeasurementRow(_Strict):
    """A measured value that isn't a lab result: a body scan's, a bone density scan's, a microbiome report's, a size on an image, a vital sign,
    a number or a result of a heart, lung, sleep, nerve, hearing, eye, EEG, allergy skin, bladder, gut or balance test."""

    page: int = Field(ge=1, description="1-based page number the value is printed on")
    kind: Literal["body_composition", "bone_density", "microbiome", "imaging", "vital_sign", "heart_test", "lung_test", "sleep_test",
                  "nerve_test", "hearing_test", "eye_test", "eeg_test", "allergy_skin_test", "bladder_test", "gut_test", "balance_test",
                  "other"] = Field(description=_KIND)
    name: str = Field(description="what was measured, exactly as printed; in a table, the column's or the row's heading")
    section: str | None = Field(default=None, description=_SECTION)
    site: str | None = Field(default=None, description=_SITE + ", as printed")
    value: str = Field(description="the value exactly as printed, including a minus sign and any < or > sign")
    unit: str | None = Field(default=None, description="the unit as printed, beside the value or in the heading")
    ref_range: str | None = Field(default=None, description="the reference range exactly as printed")
    flag: str | None = Field(default=None, description="an H, L or other flag printed beside the value")
    measured_at: str | None = Field(default=None, description="the date of the scan, or of the sample, as printed")
    method: str | None = Field(default=None, description=_METHOD + ", as printed")
    setting: Literal["clinic", "home"] | None = Field(default=None, description=_SETTING)
    position: str | None = Field(default=None, description=_POSITION + ", as printed")


class ImmunizationRow(_Strict):
    """A vaccination, given or not. It has no field for a lot number or for who gave it: neither is kept."""

    page: int = Field(ge=1, description="1-based page number it is printed on")
    vaccine: str = Field(description=_VACCINE.format("printed"))
    status: Literal["given", "not_given"] = Field(description=_VACCINE_STATUS)
    given_at: str | None = Field(default=None, description=_GIVEN_AT.format("printed"))
    dose: str | None = Field(default=None, description=_DOSE.format("printed"))
    manufacturer: str | None = None
    site: str | None = Field(default=None, description="the body site it was given in, as printed")
    given_where: str | None = Field(default=None, description=_WHERE.format("printed"))


class ProcedureRow(_Strict):
    """A procedure or an operation, done, planned or not done, with its pathology. Who did it isn't kept."""

    page: int = Field(ge=1, description="1-based page number it is printed on")
    name: str = Field(description=_PROCEDURE.format("printed"))
    status: Literal["done", "planned", "not_done"] = Field(description=_PROCEDURE_STATUS)
    done_at: str | None = Field(default=None, description=_DONE_AT.format("printed"))
    site: str | None = Field(default=None, description="the part of the body, as printed")
    side: str | None = Field(default=None, description=_SIDE.format("printed"))
    findings: str | None = Field(default=None, description="what was found, as printed")
    outcome: str | None = Field(default=None, description=_OUTCOME.format("printed"))
    specimen: str | None = Field(default=None, description=_SPECIMEN.format("printed"))
    diagnosis: str | None = Field(default=None, description=_DIAGNOSIS.format("printed"))
    grade: str | None = Field(default=None, description=_GRADE.format("printed"))
    margin: str | None = Field(default=None, description=_MARGIN.format("printed"))


class FamilyHistoryRow(_Strict):
    """One relative and one illness. The relation only: it has no field for a relative's name, birth date or anything else that says who they are."""

    page: int = Field(ge=1, description="1-based page number it is printed on")
    relation: str = Field(description=_RELATION.format("printed"))
    condition: str = Field(description=_FAMILY_CONDITION.format("printed"))
    status: Literal["present", "absent"] = Field(description=_FAMILY_STATUS)
    onset_age: str | None = Field(default=None, description=_ONSET_AGE.format("printed"))
    death_age: str | None = Field(default=None, description=_DEATH_AGE.format("printed"))
    detail: str | None = Field(default=None, description=_FAMILY_DETAIL.format("printed"))


class QuestionnaireRow(_Strict):
    """One score of a questionnaire. It has no field for the answer to a single question: none is kept."""

    page: int = Field(ge=1)
    instrument: str = Field(description=_INSTRUMENT.format("printed"))
    subscale: str | None = Field(default=None, description=_SUBSCALE.format("printed"))
    score: str = Field(description=_SCORE.format("printed"))
    max_score: str | None = Field(default=None, description=_SCORE_MAX.format("printed"))
    severity: str | None = Field(default=None, description=_SEVERITY.format("printed"))
    answered_at: str | None = Field(default=None, description=_ANSWERED_AT.format("printed"))


class CultureRow(_Strict):
    """One organism a culture grew, or what it says when it names none."""

    page: int = Field(ge=1)
    test: str | None = Field(default=None, description=_CULTURE.format("printed"))
    specimen: str | None = Field(default=None, description=_CULTURED.format("printed"))
    collected_at: str | None = Field(default=None, description="the collection date as printed")
    organism: str | None = Field(default=None, description=_ORGANISM.format("printed"))
    isolate: str | None = Field(default=None, description=_ISOLATE.format("printed"))
    result: str | None = Field(default=None, description=_CULTURE_RESULT.format("printed"))
    growth: str | None = Field(default=None, description=_GROWTH.format("printed"))


class SusceptibilityRow(_Strict):
    """One antibiotic against one organism. The row names its organism itself, so no antibiotic can end up under another."""

    page: int = Field(ge=1)
    organism: str = Field(description=_TESTED.format("printed"))
    isolate: str | None = Field(default=None, description=_ISOLATE.format("printed"))
    specimen: str | None = Field(default=None, description=_CULTURED.format("printed"))
    collected_at: str | None = Field(default=None, description="the collection date as printed")
    antibiotic: str = Field(description=_ANTIBIOTIC.format("printed"))
    value: str | None = Field(default=None, description=_MIC.format("printed"))
    unit: str | None = Field(default=None, description="the unit as printed, beside the value or in the heading")
    result: str | None = Field(default=None, description=_SUSCEPTIBLE.format("printed"))
    method: str | None = Field(default=None, description=_SUSCEPTIBILITY_METHOD.format("printed"))


class ConditionRow(_Strict):
    page: int = Field(ge=1)
    label: str = Field(description=_CONDITION.format("printed"))
    icd10: str | None = None
    status: str | None = None
    onset: str | None = None


class AllergyRow(_Strict):
    page: int = Field(ge=1)
    substance: str
    reaction: str | None = None
    severity: str | None = None
    certainty: Literal["suspected"] | None = Field(default=None, description=_CERTAINTY)


class IdeaRow(_Strict):
    """What somebody thinks the patient may have, or should have tested or try: kept apart from the facts."""

    page: int = Field(ge=1)
    kind: Literal["cause", "test", "treatment", "allergy"] = Field(description=_IDEA_KIND)
    label: str = Field(description=_IDEA.format("printed"))
    raised_by: Literal["clinician", "self", "ai", "web", "other_person"] = Field(description=_RAISED_BY)
    ruled_out_by: Literal["clinician", "self", "ai", "web", "other_person"] | None = Field(default=None, description=_RULED_OUT_BY)
    detail: str | None = Field(default=None, description=_IDEA_DETAIL.format("printed"))


class SymptomRow(_Strict):
    """Something the patient feels or notices, with its course: one row however often the document mentions it."""

    page: int = Field(ge=1)
    title: str = Field(description=_SYMPTOM.format("printed"))
    body_site: str | None = Field(default=None, description=_BODY_SITE.format("printed"))
    onset: str | None = Field(default=None, description=_SYMPTOM_ONSET.format("printed"))
    ended: str | None = Field(default=None, description=_SYMPTOM_ENDED.format("printed"))
    course: str | None = Field(default=None, description=_COURSE.format("printed"))
    triggers: str | None = Field(default=None, description=_TRIGGERS.format("printed"))
    relief: str | None = Field(default=None, description=_RELIEF.format("printed"))
    treatment_tried: str | None = Field(default=None, description=_TRIED.format("printed"))
    status: Literal["active", "resolved", "unknown"] = Field(description=_SYMPTOM_STATUS)
    detail: str | None = Field(default=None, description=_SYMPTOM_DETAIL.format("printed"))


class ImagingRow(_Strict):
    page: int = Field(ge=1)
    modality: str | None = None
    region: str | None = None
    impression: str | None = None
    incidental: str | None = None


class NoteRow(_Strict):
    page: int = Field(ge=1)
    section: str | None = None
    text: str


class FollowUpRow(_Strict):
    page: int = Field(ge=1)
    text: str
    due_by: str | None = None


class MedMentionRow(_Strict):
    """A medication named in the document; reviewed on the screen, then loaded into `record_med_mentions` (M2a)."""

    page: int = Field(ge=1)
    name_raw: str = Field(description="the medication's name exactly as printed, brand or generic, with its strength if printed with it")
    dose_raw: str | None = Field(default=None, description="the dose as printed, as 20 mg or 1 tablet")
    sig_raw: str | None = Field(default=None, description="how it is taken, as printed, as once daily at night")
    context: Literal["med_list", "started", "stopped", "prescribed", "allergy"] | None = Field(
        default=None,
        description="where it is named: med_list (a list of current medications), started, stopped, prescribed, or allergy",
    )


class Extraction(_Strict):
    doc_type: str = Field(description="lab_report, visit_note, imaging_report, body_scan, microbiome_report, referral, letter or other")
    doc_date: str | None = None
    facility: str | None = None
    clinician: str | None = None
    lab_results: list[LabRow] = []
    measurements: list[MeasurementRow] = []
    conditions: list[ConditionRow] = []
    allergies: list[AllergyRow] = []
    imaging_studies: list[ImagingRow] = []
    notes: list[NoteRow] = []
    follow_ups: list[FollowUpRow] = []
    med_mentions: list[MedMentionRow] = []
    immunizations: list[ImmunizationRow] = []
    procedures: list[ProcedureRow] = []
    family_history: list[FamilyHistoryRow] = []
    questionnaires: list[QuestionnaireRow] = []
    cultures: list[CultureRow] = []
    susceptibilities: list[SusceptibilityRow] = []
    ideas: list[IdeaRow] = []
    symptoms: list[SymptomRow] = []


PROMPT = """\
You transcribe one medical document into JSON that follows the given schema.

Rules:
- Copy every value exactly as printed, as a string: keep "<", ">", decimal
  places and units as they appear. Never compute, convert, round or correct.
- One lab_results item per printed result row. The test name, its value, its
  unit and its reference range must come from the same printed row.
- Put the reference range in ref_range, never in value.
- Each result goes in one list only, lab_results, measurements, questionnaires,
  cultures or susceptibilities:
  - lab_results: tests on blood, urine, semen, stool or another sample that
    give a conventional result. Every value of a semen analysis goes here, and
    so do stool tests such as calprotectin, elastase, occult blood, pH, or a
    test for a named pathogen, toxin or parasite. A PCR, an antigen or an
    antibody test for a named germ stays here, whatever the sample, and so
    does a Gram stain or a urine microscopy printed beside a culture.
  - measurements: the numbers of a body scan or a bone density scan (kind
    body_composition or bone_density); the amounts, shares, diversity and
    balance scores of gut bacteria (kind microbiome); sizes or counts in an
    ultrasound or other imaging report (kind imaging), whose findings and
    impression still go whole in imaging_studies; and vital signs (kind
    vital_sign): blood pressure, pulse, temperature, breathing rate, oxygen
    saturation, and the height and weight taken at a visit or at home.
  - measurements as well: the numbers of an ECG, a heart monitor, an
    echocardiogram or a stress test (kind heart_test), a lung function test
    (lung_test), a sleep study (sleep_test), a nerve conduction or muscle test
    (nerve_test), a hearing test (hearing_test) and an eye exam (eye_test). An
    echocardiogram's findings and impression still go whole in imaging_studies.
  - measurements too: the results of an EEG (kind eeg_test); of an allergy skin
    test, prick, intradermal or patch (allergy_skin_test); of a bladder function
    test, as urodynamics or uroflowmetry, with the residual measured there
    (bladder_test); of a gut motility or reflux test, as esophageal or anorectal
    manometry, pH or impedance monitoring, gastric emptying, a transit study or
    a hydrogen or methane breath test (gut_test); and of a balance test, as VNG
    or ENG, calorics, vHIT, VEMP, rotary chair or posturography (balance_test).
  - An allergy blood test, as IgE to an allergen, and a urea breath test for
    H. pylori are lab_results. A tuberculin skin test is kind other. A post-void
    residual in an ultrasound report is kind imaging.
- For the numbers of those tests: put the ear, eye, nerve, muscle or limb in
  site, and in section what the value was measured under, as post-bronchodilator,
  REM, peak exercise or air conduction. A measured value and its percent of
  predicted are two items, the second with "% predicted" in section; a
  predicted or normal value alone is not an item. An audiogram's threshold is
  one item per ear and frequency, with the frequency as its name. A rate, a
  pressure or an oxygen level taken during the test is the test's, not a vital
  sign. Copy only printed numbers: never read one off a curve, a tracing or a
  plotted chart.
- For the EEG, skin, bladder, gut and balance tests, give in method the test's
  own name as printed, as Uroflowmetry, High-resolution manometry or Caloric
  test, and keep apart in site and section whatever the report keeps apart:
  - EEG: the electrode or head region in site; in section the state, as awake,
    drowsy, hyperventilation or photic stimulation.
  - skin test: one item per allergen, with the allergen as its name; when both
    are printed, the wheal and the flare are two items. In section, in this
    order: prick, intradermal or patch; wheal or flare; the dilution; the
    reading time, as 48 h; and control for the histamine and the saline control,
    which are items too. The arm or the back goes in site.
  - bladder: in section the phase, as free flow, filling, first desire, voiding
    or at leak, and the body position.
  - gut: the sphincter, the level or the probe's height in site; in section the
    swallow or the maneuver, the body position, the meal or the sugar drunk, on
    or off acid medicine, and the time point, as 4 h: one item per time point.
  - balance: the ear, the ear canal, or the side a weakness or preponderance is
    given to, in site; in section warm or cool, the head or body position, the
    speed or frequency, the sound level, or the condition.
- A result of a test printed in words or as a grade, as negative, normal, absent
  or 2+, is an item with that as its value. Keep it as printed: never turn a
  grade into a number, or a size into a grade.
- A positive skin test or a positive IgE is a test result, never an allergy: it
  makes no allergies item and no med_mentions item with context allergy. Those
  hold only what the document itself says the patient is allergic to.
- When a test is made with images or a tracer, as a gastric emptying scan, a
  transit study or video urodynamics, its findings and impression go whole in
  imaging_studies, and its numbers in measurements. The findings, interpretation
  and impression of any other test go whole in notes, under their own heading.
- A blood pressure is one item with its value as printed, as 128/82; never
  split it. Give its arm in site and the cuff or device in method. Give a
  vital sign's setting only when the document says it was taken at a clinic
  or at home; never work it out from the kind of document. A goal, a target
  or a normal range is not a vital sign.
- One measurements item per printed value: per site, per date and per unit. A
  T-score and a Z-score are each their own item. When a report shows earlier
  scans beside this one, give each its own item with its own date in
  measured_at. Keep every minus sign. Give the method on every item the
  report's device or technique applies to, and leave it out when the report
  doesn't name one.
- A questionnaire filled in about the patient, as PHQ-9, GAD-7, AUDIT-C, a pain
  score or a disability index, goes in questionnaires and in no other list: one
  item per printed score, the total and each subscale apart, each with its own
  date. A total goes in only when it is printed: never add up the answers. Give
  the severity only in the words printed as this patient's result: never work it
  out from the score or from a key of score bands. The answers to its single
  questions, and their points, go in no list, notes included. A score with a
  percent sign and one without are two items. A score a body scan, a stool
  report, a sleep study or another test gives is not a questionnaire.
- A culture, where a lab grows what is in a sample, goes in cultures and in no
  other list: one item per organism it names, or one item with the words in
  result when it names none, as No growth. Give the sample and its collection
  date on every item.
- One susceptibilities item per antibiotic, per organism and per method. When
  a report tests two organisms, in columns side by side or in one table after
  the other, read which organism each value stands under, and name that
  organism on the item. When you can't tell which organism a value belongs to,
  leave the item out. Copy S, I, R, SDD or NS as printed, and never supply one
  from the value or from a breakpoint.
- Give the 1-based page number of every item.
- One immunizations item per vaccine dose, and one procedures item per
  procedure, operation, endoscopy or biopsy. Say in status whether it
  happened. Never call an item given or done when the document says it was
  refused, declined, deferred, cancelled, ordered, planned or recommended,
  or only asks about it: a vaccine only offered or due is not_given, and a
  procedure still ahead is planned and goes in follow_ups as well. Laboratory
  tests and plain imaging such as an X-ray, CT, MRI or ultrasound are not
  procedures. Put a biopsy's or an operation's pathology on its own
  procedures item: specimen, diagnosis, grade and margin.
- Copy the date of a dose or a procedure with the detail printed: a year stays
  a year and a month a month. Never fill in a day or a month, and never use
  the document's date for it.
- Leave out vaccine lot numbers, and the names of the people who gave a
  vaccine or did a procedure, in any field of those two lists.
- One family_history item per relative and illness, with the relation only, as
  mother, maternal aunt or half brother. A line that says the family doesn't
  have an illness is one item with status absent; a line that says nothing is
  known, or asks, is no item. A relative's illness is never the patient's own:
  it goes in family_history and in no other list, and the patient's own
  illness never goes in family_history. Never give a relative's name, initials,
  birth date, year of birth or death, or where they live, in any field of any
  list, notes included; write the relation in its place.
- conditions holds only a diagnosis a clinician made: one a clinic's document
  states, or one the patient says a clinician gave them. A diagnosis that is
  possible, probable, likely, presumed, suspected, considered or to be ruled
  out, or that has a question mark, is not one: it is an ideas item.
- One ideas item per cause, test, treatment or allergy that somebody thinks of
  and nobody has established, with who raised it in raised_by. When the
  document says somebody ruled it out, keep the item and say who in
  ruled_out_by. A cause a clinician only suspects is an ideas item. A test or a
  procedure a clinician ordered or recommended is not one: it goes in
  follow_ups, and in procedures as planned.
- Whatever a chatbot or an assistant suggested goes in ideas and in no other
  list: its causes, tests, treatments, allergies and advice.
- One symptoms item per symptom the patient has or had, with its dates and
  course, however often the document mentions it. A symptom the document says
  the patient doesn't have is no item. Its cause is never part of it: a cause
  somebody suggested is an ideas item.
- An allergy the patient or a clinic only suspects stays in allergies, with
  certainty suspected.
- When the patient wrote the document, or it comes from a chat with an AI, a
  line that gives an ideas item is not copied to notes. In a clinic's document
  the notes keep every line whole.
- In a chat with an AI, only what the patient says about themselves gives
  symptoms, dates, medications, results, measurements or any other fact. What
  the assistant says gives ideas and nothing else, even when it repeats a fact.
  When you can't tell who said a line, treat it as the assistant's.
- The health of anyone who is not the patient or a blood relative goes in no
  list, notes included.
- One med_mentions item per medication the document names: in a medication
  list, started, stopped or prescribed in the text, or named as an allergy.
  Copy name, dose and instructions as printed; don't look up or expand them.
  One that somebody only suggested is an ideas item, never a mention.
- Leave out the patient's identity: no names, dates of birth, ages, addresses,
  phone numbers, emails, record numbers or other identifiers, in any field.
  A body scan prints the patient's age and birth date beside its results:
  neither is a result.
- Do not interpret, summarize or add medical judgement. If a field is not
  printed, leave it out.
- The text layer, when given, is the document's own text for that page; use
  it to read characters, and the image to see which values share a row.
"""

# Said with each document (transcribe.py): the rules above turn on who wrote it (`records.AUTHORS`).
AUTHOR_LINES = {
    "provider": "A clinic, a lab or a pharmacy wrote this document.",
    "self": "The patient wrote this document.",
    "ai": "This document is a chat between the patient and an AI, or an AI's summary of one.",
}


def contract_hash() -> str:
    """A hash of the prompt, the authors' lines and the schema, which tests pin to `PROMPT_VERSION`."""
    blob = json.dumps({"prompt": PROMPT, "authors": AUTHOR_LINES, "schema": Extraction.model_json_schema()}, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def validate(raw: dict) -> Extraction:
    """Parse a transcriber's reply. The error names field paths and error kinds, never the values."""
    from diagnoser.errors import UserError

    try:
        return Extraction.model_validate(raw)
    except ValidationError as exc:
        where = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '(top)'}: {e['type']}" for e in exc.errors(include_input=False, include_url=False)[:10]
        )
        raise UserError(f"the transcriber's reply doesn't fit the extraction contract ({where})") from None


# ---- route B: a Markdown or plain-text document (PLAN §6.4) -------------------------
#
# The same transcription with the text alone: every row cites the numbered lines it
# comes from (`line`, and `line_end` for a run of lines) in place of a page. Its own
# version, pinned beside the PDF one; the cache key adds the converter's version.

TEXT_PROMPT_VERSION = "text-7"


class _Lines(_Strict):
    line: int = Field(ge=1, description="the number of the first line the item is written on")
    line_end: int | None = Field(default=None, ge=1, description="the number of the last line, when the item runs over several")


class TextLabRow(_Lines):
    analyte: str = Field(description="the test name exactly as written")
    value: str = Field(description="the result exactly as written, including any < or > sign")
    unit: str | None = Field(default=None, description="the unit as written")
    ref_range: str | None = Field(default=None, description="the reference range exactly as written")
    flag: str | None = Field(default=None, description="an H, L or other flag written beside the result")
    collected_at: str | None = Field(default=None, description="the collection date or time as written")
    specimen: str | None = None


class TextMeasurementRow(_Lines):
    kind: Literal["body_composition", "bone_density", "microbiome", "imaging", "vital_sign", "heart_test", "lung_test", "sleep_test",
                  "nerve_test", "hearing_test", "eye_test", "eeg_test", "allergy_skin_test", "bladder_test", "gut_test", "balance_test",
                  "other"] = Field(description=_KIND)
    name: str = Field(description="what was measured, exactly as written; in a table, the column's or the row's heading")
    section: str | None = Field(default=None, description=_SECTION)
    site: str | None = Field(default=None, description=_SITE + ", as written")
    value: str = Field(description="the value exactly as written, including a minus sign and any < or > sign")
    unit: str | None = Field(default=None, description="the unit as written, beside the value or in the heading")
    ref_range: str | None = Field(default=None, description="the reference range exactly as written")
    flag: str | None = Field(default=None, description="an H, L or other flag written beside the value")
    measured_at: str | None = Field(default=None, description="the date of the scan, or of the sample, as written")
    method: str | None = Field(default=None, description=_METHOD + ", as written")
    setting: Literal["clinic", "home"] | None = Field(default=None, description=_SETTING)
    position: str | None = Field(default=None, description=_POSITION + ", as written")


class TextImmunizationRow(_Lines):
    """A vaccination, given or not. It has no field for a lot number or for who gave it: neither is kept."""

    vaccine: str = Field(description=_VACCINE.format("written"))
    status: Literal["given", "not_given"] = Field(description=_VACCINE_STATUS)
    given_at: str | None = Field(default=None, description=_GIVEN_AT.format("written"))
    dose: str | None = Field(default=None, description=_DOSE.format("written"))
    manufacturer: str | None = None
    site: str | None = Field(default=None, description="the body site it was given in, as written")
    given_where: str | None = Field(default=None, description=_WHERE.format("written"))


class TextProcedureRow(_Lines):
    """A procedure or an operation, done, planned or not done, with its pathology. Who did it isn't kept."""

    name: str = Field(description=_PROCEDURE.format("written"))
    status: Literal["done", "planned", "not_done"] = Field(description=_PROCEDURE_STATUS)
    done_at: str | None = Field(default=None, description=_DONE_AT.format("written"))
    site: str | None = Field(default=None, description="the part of the body, as written")
    side: str | None = Field(default=None, description=_SIDE.format("written"))
    findings: str | None = Field(default=None, description="what was found, as written")
    outcome: str | None = Field(default=None, description=_OUTCOME.format("written"))
    specimen: str | None = Field(default=None, description=_SPECIMEN.format("written"))
    diagnosis: str | None = Field(default=None, description=_DIAGNOSIS.format("written"))
    grade: str | None = Field(default=None, description=_GRADE.format("written"))
    margin: str | None = Field(default=None, description=_MARGIN.format("written"))


class TextFamilyHistoryRow(_Lines):
    """One relative and one illness. The relation only: it has no field for a relative's name, birth date or anything else that says who they are."""

    relation: str = Field(description=_RELATION.format("written"))
    condition: str = Field(description=_FAMILY_CONDITION.format("written"))
    status: Literal["present", "absent"] = Field(description=_FAMILY_STATUS)
    onset_age: str | None = Field(default=None, description=_ONSET_AGE.format("written"))
    death_age: str | None = Field(default=None, description=_DEATH_AGE.format("written"))
    detail: str | None = Field(default=None, description=_FAMILY_DETAIL.format("written"))


class TextQuestionnaireRow(_Lines):
    """One score of a questionnaire. It has no field for the answer to a single question: none is kept."""

    instrument: str = Field(description=_INSTRUMENT.format("written"))
    subscale: str | None = Field(default=None, description=_SUBSCALE.format("written"))
    score: str = Field(description=_SCORE.format("written"))
    max_score: str | None = Field(default=None, description=_SCORE_MAX.format("written"))
    severity: str | None = Field(default=None, description=_SEVERITY.format("written"))
    answered_at: str | None = Field(default=None, description=_ANSWERED_AT.format("written"))


class TextCultureRow(_Lines):
    """One organism a culture grew, or what it says when it names none."""

    test: str | None = Field(default=None, description=_CULTURE.format("written"))
    specimen: str | None = Field(default=None, description=_CULTURED.format("written"))
    collected_at: str | None = Field(default=None, description="the collection date as written")
    organism: str | None = Field(default=None, description=_ORGANISM.format("written"))
    isolate: str | None = Field(default=None, description=_ISOLATE.format("written"))
    result: str | None = Field(default=None, description=_CULTURE_RESULT.format("written"))
    growth: str | None = Field(default=None, description=_GROWTH.format("written"))


class TextSusceptibilityRow(_Lines):
    """One antibiotic against one organism. The row names its organism itself, so no antibiotic can end up under another."""

    organism: str = Field(description=_TESTED.format("written"))
    isolate: str | None = Field(default=None, description=_ISOLATE.format("written"))
    specimen: str | None = Field(default=None, description=_CULTURED.format("written"))
    collected_at: str | None = Field(default=None, description="the collection date as written")
    antibiotic: str = Field(description=_ANTIBIOTIC.format("written"))
    value: str | None = Field(default=None, description=_MIC.format("written"))
    unit: str | None = Field(default=None, description="the unit as written, beside the value or in the heading")
    result: str | None = Field(default=None, description=_SUSCEPTIBLE.format("written"))
    method: str | None = Field(default=None, description=_SUSCEPTIBILITY_METHOD.format("written"))


class TextConditionRow(_Lines):
    label: str = Field(description=_CONDITION.format("written"))
    icd10: str | None = None
    status: str | None = None
    onset: str | None = None


class TextAllergyRow(_Lines):
    substance: str
    reaction: str | None = None
    severity: str | None = None
    certainty: Literal["suspected"] | None = Field(default=None, description=_CERTAINTY)


class TextIdeaRow(_Lines):
    """What somebody thinks the patient may have, or should have tested or try: kept apart from the facts."""

    kind: Literal["cause", "test", "treatment", "allergy"] = Field(description=_IDEA_KIND)
    label: str = Field(description=_IDEA.format("written"))
    raised_by: Literal["clinician", "self", "ai", "web", "other_person"] = Field(description=_RAISED_BY)
    ruled_out_by: Literal["clinician", "self", "ai", "web", "other_person"] | None = Field(default=None, description=_RULED_OUT_BY)
    detail: str | None = Field(default=None, description=_IDEA_DETAIL.format("written"))


class TextSymptomRow(_Lines):
    """Something the patient feels or notices, with its course: one row however often the document mentions it."""

    title: str = Field(description=_SYMPTOM.format("written"))
    body_site: str | None = Field(default=None, description=_BODY_SITE.format("written"))
    onset: str | None = Field(default=None, description=_SYMPTOM_ONSET.format("written"))
    ended: str | None = Field(default=None, description=_SYMPTOM_ENDED.format("written"))
    course: str | None = Field(default=None, description=_COURSE.format("written"))
    triggers: str | None = Field(default=None, description=_TRIGGERS.format("written"))
    relief: str | None = Field(default=None, description=_RELIEF.format("written"))
    treatment_tried: str | None = Field(default=None, description=_TRIED.format("written"))
    status: Literal["active", "resolved", "unknown"] = Field(description=_SYMPTOM_STATUS)
    detail: str | None = Field(default=None, description=_SYMPTOM_DETAIL.format("written"))


class TextImagingRow(_Lines):
    modality: str | None = None
    region: str | None = None
    impression: str | None = None
    incidental: str | None = None


class TextNoteRow(_Lines):
    section: str | None = None
    text: str


class TextFollowUpRow(_Lines):
    text: str
    due_by: str | None = None


class TextMedMentionRow(_Lines):
    name_raw: str = Field(description="the medication's name exactly as written, brand or generic, with its strength if written with it")
    dose_raw: str | None = Field(default=None, description="the dose as written, as 20 mg or 1 tablet")
    sig_raw: str | None = Field(default=None, description="how it is taken, as written, as once daily at night")
    context: Literal["med_list", "started", "stopped", "prescribed", "allergy"] | None = Field(
        default=None,
        description="where it is named: med_list (a list of current medications), started, stopped, prescribed, or allergy",
    )


class TextExtraction(_Strict):
    doc_type: str = Field(description="lab_report, visit_note, imaging_report, body_scan, microbiome_report, referral, letter, personal_note or other")
    doc_date: str | None = None
    facility: str | None = None
    clinician: str | None = None
    lab_results: list[TextLabRow] = []
    measurements: list[TextMeasurementRow] = []
    conditions: list[TextConditionRow] = []
    allergies: list[TextAllergyRow] = []
    imaging_studies: list[TextImagingRow] = []
    notes: list[TextNoteRow] = []
    follow_ups: list[TextFollowUpRow] = []
    med_mentions: list[TextMedMentionRow] = []
    immunizations: list[TextImmunizationRow] = []
    procedures: list[TextProcedureRow] = []
    family_history: list[TextFamilyHistoryRow] = []
    questionnaires: list[TextQuestionnaireRow] = []
    cultures: list[TextCultureRow] = []
    susceptibilities: list[TextSusceptibilityRow] = []
    ideas: list[TextIdeaRow] = []
    symptoms: list[TextSymptomRow] = []


TEXT_PROMPT = """\
You transcribe one medical document, given as numbered lines of text, into JSON
that follows the given schema.

Rules:
- Copy every value exactly as written, as a string: keep "<", ">", decimal
  places and units as they appear. Never compute, convert, round or correct.
- One lab_results item per written result. The test name, its value, its unit
  and its reference range must come from the same line or run of lines.
- Put the reference range in ref_range, never in value. A date is never a value.
- Each result goes in one list only, lab_results, measurements, questionnaires,
  cultures or susceptibilities:
  - lab_results: tests on blood, urine, semen, stool or another sample that
    give a conventional result. Every value of a semen analysis goes here, and
    so do stool tests such as calprotectin, elastase, occult blood, pH, or a
    test for a named pathogen, toxin or parasite. A PCR, an antigen or an
    antibody test for a named germ stays here, whatever the sample, and so
    does a Gram stain or a urine microscopy printed beside a culture.
  - measurements: the numbers of a body scan or a bone density scan (kind
    body_composition or bone_density); the amounts, shares, diversity and
    balance scores of gut bacteria (kind microbiome); sizes or counts in an
    ultrasound or other imaging report (kind imaging), whose findings and
    impression still go whole in imaging_studies; and vital signs (kind
    vital_sign): blood pressure, pulse, temperature, breathing rate, oxygen
    saturation, and the height and weight taken at a visit or at home.
  - measurements as well: the numbers of an ECG, a heart monitor, an
    echocardiogram or a stress test (kind heart_test), a lung function test
    (lung_test), a sleep study (sleep_test), a nerve conduction or muscle test
    (nerve_test), a hearing test (hearing_test) and an eye exam (eye_test). An
    echocardiogram's findings and impression still go whole in imaging_studies.
  - measurements too: the results of an EEG (kind eeg_test); of an allergy skin
    test, prick, intradermal or patch (allergy_skin_test); of a bladder function
    test, as urodynamics or uroflowmetry, with the residual measured there
    (bladder_test); of a gut motility or reflux test, as esophageal or anorectal
    manometry, pH or impedance monitoring, gastric emptying, a transit study or
    a hydrogen or methane breath test (gut_test); and of a balance test, as VNG
    or ENG, calorics, vHIT, VEMP, rotary chair or posturography (balance_test).
  - An allergy blood test, as IgE to an allergen, and a urea breath test for
    H. pylori are lab_results. A tuberculin skin test is kind other. A post-void
    residual in an ultrasound report is kind imaging.
- For the numbers of those tests: put the ear, eye, nerve, muscle or limb in
  site, and in section what the value was measured under, as post-bronchodilator,
  REM, peak exercise or air conduction. A measured value and its percent of
  predicted are two items, the second with "% predicted" in section; a
  predicted or normal value alone is not an item. An audiogram's threshold is
  one item per ear and frequency, with the frequency as its name. A rate, a
  pressure or an oxygen level taken during the test is the test's, not a vital
  sign. Copy only written numbers: never read one off a curve, a tracing or a
  plotted chart.
- For the EEG, skin, bladder, gut and balance tests, give in method the test's
  own name as written, as Uroflowmetry, High-resolution manometry or Caloric
  test, and keep apart in site and section whatever the report keeps apart:
  - EEG: the electrode or head region in site; in section the state, as awake,
    drowsy, hyperventilation or photic stimulation.
  - skin test: one item per allergen, with the allergen as its name; when both
    are written, the wheal and the flare are two items. In section, in this
    order: prick, intradermal or patch; wheal or flare; the dilution; the
    reading time, as 48 h; and control for the histamine and the saline control,
    which are items too. The arm or the back goes in site.
  - bladder: in section the phase, as free flow, filling, first desire, voiding
    or at leak, and the body position.
  - gut: the sphincter, the level or the probe's height in site; in section the
    swallow or the maneuver, the body position, the meal or the sugar drunk, on
    or off acid medicine, and the time point, as 4 h: one item per time point.
  - balance: the ear, the ear canal, or the side a weakness or preponderance is
    given to, in site; in section warm or cool, the head or body position, the
    speed or frequency, the sound level, or the condition.
- A result of a test written in words or as a grade, as negative, normal, absent
  or 2+, is an item with that as its value. Keep it as written: never turn a
  grade into a number, or a size into a grade.
- A positive skin test or a positive IgE is a test result, never an allergy: it
  makes no allergies item and no med_mentions item with context allergy. Those
  hold only what the document itself says the patient is allergic to.
- When a test is made with images or a tracer, as a gastric emptying scan, a
  transit study or video urodynamics, its findings and impression go whole in
  imaging_studies, and its numbers in measurements. The findings, interpretation
  and impression of any other test go whole in notes, under their own heading.
- A blood pressure is one item with its value as written, as 128/82; never
  split it. Give its arm in site and the cuff or device in method. Give a
  vital sign's setting only when the document says it was taken at a clinic
  or at home; never work it out from the kind of document. A goal, a target
  or a normal range is not a vital sign.
- One measurements item per written value: per site, per date and per unit. A
  T-score and a Z-score are each their own item. When a report shows earlier
  scans beside this one, give each its own item with its own date in
  measured_at. Keep every minus sign. Give the method on every item the
  report's device or technique applies to, and leave it out when the report
  doesn't name one.
- A questionnaire filled in about the patient, as PHQ-9, GAD-7, AUDIT-C, a pain
  score or a disability index, goes in questionnaires and in no other list: one
  item per written score, the total and each subscale apart, each with its own
  date. A total goes in only when it is written: never add up the answers. Give
  the severity only in the words written as this patient's result: never work it
  out from the score or from a key of score bands. The answers to its single
  questions, and their points, go in no list, notes included. A score with a
  percent sign and one without are two items. A score a body scan, a stool
  report, a sleep study or another test gives is not a questionnaire.
- A culture, where a lab grows what is in a sample, goes in cultures and in no
  other list: one item per organism it names, or one item with the words in
  result when it names none, as No growth. Give the sample and its collection
  date on every item.
- One susceptibilities item per antibiotic, per organism and per method. When
  a report tests two organisms, in columns side by side or in one table after
  the other, read which organism each value stands under, and name that
  organism on the item. When you can't tell which organism a value belongs to,
  leave the item out. Copy S, I, R, SDD or NS as written, and never supply one
  from the value or from a breakpoint.
- Give every item the number of the line it is written on, in line, and the
  last line in line_end when it runs over several lines. The numbers are the
  ones before each line; never count lines yourself.
- One immunizations item per vaccine dose, and one procedures item per
  procedure, operation, endoscopy or biopsy. Say in status whether it
  happened. Never call an item given or done when the document says it was
  refused, declined, deferred, cancelled, ordered, planned or recommended,
  or only asks about it: a vaccine only offered or due is not_given, and a
  procedure still ahead is planned and goes in follow_ups as well. Laboratory
  tests and plain imaging such as an X-ray, CT, MRI or ultrasound are not
  procedures. Put a biopsy's or an operation's pathology on its own
  procedures item: specimen, diagnosis, grade and margin.
- Copy the date of a dose or a procedure with the detail written: a year stays
  a year and a month a month. Never fill in a day or a month, and never use
  the document's date for it.
- Leave out vaccine lot numbers, and the names of the people who gave a
  vaccine or did a procedure, in any field of those two lists.
- One family_history item per relative and illness, with the relation only, as
  mother, maternal aunt or half brother. A line that says the family doesn't
  have an illness is one item with status absent; a line that says nothing is
  known, or asks, is no item. A relative's illness is never the patient's own:
  it goes in family_history and in no other list, and the patient's own
  illness never goes in family_history. Never give a relative's name, initials,
  birth date, year of birth or death, or where they live, in any field of any
  list, notes included; write the relation in its place.
- conditions holds only a diagnosis a clinician made: one a clinic's document
  states, or one the patient says a clinician gave them. A diagnosis that is
  possible, probable, likely, presumed, suspected, considered or to be ruled
  out, or that has a question mark, is not one: it is an ideas item.
- One ideas item per cause, test, treatment or allergy that somebody thinks of
  and nobody has established, with who raised it in raised_by. When the
  document says somebody ruled it out, keep the item and say who in
  ruled_out_by. A cause a clinician only suspects is an ideas item. A test or a
  procedure a clinician ordered or recommended is not one: it goes in
  follow_ups, and in procedures as planned.
- Whatever a chatbot or an assistant suggested goes in ideas and in no other
  list: its causes, tests, treatments, allergies and advice.
- One symptoms item per symptom the patient has or had, with its dates and
  course, however often the document mentions it. A symptom the document says
  the patient doesn't have is no item. Its cause is never part of it: a cause
  somebody suggested is an ideas item.
- An allergy the patient or a clinic only suspects stays in allergies, with
  certainty suspected.
- When the patient wrote the document, or it comes from a chat with an AI, a
  line that gives an ideas item is not copied to notes. In a clinic's document
  the notes keep every line whole.
- In a chat with an AI, only what the patient says about themselves gives
  symptoms, dates, medications, results, measurements or any other fact. What
  the assistant says gives ideas and nothing else, even when it repeats a fact.
  When you can't tell who said a line, treat it as the assistant's.
- The health of anyone who is not the patient or a blood relative goes in no
  list, notes included.
- One med_mentions item per medication the document names: in a medication
  list, started, stopped or prescribed in the text, or named as an allergy.
  Copy name, dose and instructions as written; don't look up or expand them.
  One that somebody only suggested is an ideas item, never a mention.
- Leave out the patient's identity: no names, dates of birth, ages, addresses,
  phone numbers, emails, record numbers or other identifiers, in any field. A
  body scan gives the patient's age and birth date beside its results: neither
  is a result. Text shown as [redacted] stays out.
- The Markdown marks (#, *, _, |, -) are layout, not values.
- Do not interpret, summarize or add medical judgement. If a field is not
  written, leave it out.
"""


def text_contract_hash() -> str:
    """A hash of the text prompt, the authors' lines and its schema, which tests pin to `TEXT_PROMPT_VERSION`."""
    blob = json.dumps({"prompt": TEXT_PROMPT, "authors": AUTHOR_LINES, "schema": TextExtraction.model_json_schema()}, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def validate_text(raw: dict) -> TextExtraction:
    """Parse a transcriber's reply for a text document; the error names field paths and kinds, never values."""
    from diagnoser.errors import UserError

    try:
        return TextExtraction.model_validate(raw)
    except ValidationError as exc:
        where = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '(top)'}: {e['type']}" for e in exc.errors(include_input=False, include_url=False)[:10]
        )
        raise UserError(f"the transcriber's reply doesn't fit the text extraction contract ({where})") from None
