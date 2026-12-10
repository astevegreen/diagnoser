"""An issue's body system, its one-time history questions, and the check-in suggestions for each system (owner, 10 Dec 2026).

The check-in (`checkin_form.py`) records how an issue is from day to day; the history records, once, the
details that tell one cause from another and that people leave out because nobody asked: where it spreads,
how it started, whether it wakes them at night. Every history question has "not sure" as an answer, and a
question left unanswered counts as not asked, never as a no: a differential may cite an answer, and only a
"no" someone gave is a negative.

The questions are grouped by body system. Everyone answers `COMMON`, less the ones the system `skip`s (where
in the body, for the mind or the whole body); an issue whose body system is set also gets that system's own
questions. An issue with no body system (every issue reported before this list existed) keeps the
joint-and-tendon check-in it had, stiffness included, until one is picked. A system with `crisis` shows that
line on the issue, on the page, at all times, and so does any issue with an answer in `CRISIS_ANSWERS`. No
question asks about thoughts of self-harm until a red-flag rule can act on the answer (owner, 10 Dec 2026).

Each question may carry `term`, the clinical word for what it asks, which the page shows beside it so the
owner learns the vocabulary a clinician uses. The wording of every question, choice and term is medical, and
the owner's to change.
"""

from __future__ import annotations

from dataclasses import dataclass

NOT_SURE = "not sure"
YES_NO = ("yes", "no", NOT_SURE)
ANSWER_MAX = 60  # characters in one choice
LEGACY = "msk"  # what an issue without a body system is checked in as: the joint-and-tendon check-in it always had


@dataclass(frozen=True)
class Question:
    key: str
    text: str
    choices: tuple[str, ...] = YES_NO
    detail: str | None = None  # the hint of an optional typed detail ("where to?"), or None for no detail
    term: str | None = None  # what a clinician calls it


@dataclass(frozen=True)
class System:
    key: str
    label: str  # the same on the page and the phone Form
    character: tuple[str, ...]  # the check-in's "What does it feel like?" suggestions
    triggers: tuple[str, ...]  # the check-in's "What seemed to trigger or worsen it?" suggestions
    stiffness: bool  # whether the check-in asks for morning stiffness
    questions: tuple[Question, ...]
    skip: tuple[str, ...] = ()  # keys of `COMMON` questions that don't fit this system
    crisis: str | None = None  # a line the page shows on every issue of this system


COMMON = (
    Question("side", "Which side is it on?", ("left", "right", "both", "in the middle", "all over", NOT_SURE), term="laterality"),
    Question("spread", "Does it spread to, or move to, anywhere else?", detail="where to?", term="radiation"),
    Question("start", "How did it start?", ("suddenly, within minutes", "over hours or days", "gradually, over weeks or longer", NOT_SURE),
             term="mode of onset"),
    Question("start_event", "Did anything happen shortly before it started: an injury, an illness, a new activity or a new medicine?",
             detail="what?", term="precipitating event"),
    Question("pattern", "Is it there all the time, or does it come and go?", ("all the time", "comes and goes", NOT_SURE),
             term="constant or intermittent"),
    Question("time_of_day", "When is it worst?", ("on waking", "during the day", "in the evening", "at night", "no particular time", NOT_SURE),
             term="diurnal pattern"),
    Question("night", "Does it wake you at night?", term="nocturnal symptoms"),
    Question("rest", "Is it there even when you are resting?", term="symptoms at rest"),
    Question("course", "Since it started, has it been…", ("getting better", "getting worse", "about the same", "up and down", NOT_SURE),
             term="course"),
    Question("before", "Have you had this before?", detail="when, and what helped?", term="previous episodes"),
    Question("fever", "Have you had a fever, chills or sweats with it?", term="constitutional symptoms"),
    Question("weight_loss", "Have you lost weight without trying since it began?", term="unintentional weight loss"),
)

CRISIS = ("If you have thoughts of harming yourself or of ending your life, get help now: call or text 988 in the US or "
          "Canada, or call your local emergency number.")
CRISIS_ANSWERS = {"gen_mood": "yes"}  # a history answer that brings the crisis line up on an issue of any body system

SYSTEMS = (
    System(
        "msk", "Joints, muscles, tendons or bones",
        ("dull ache", "sharp", "throbbing", "burning", "tight", "stiff", "tingling"),
        ("running", "walking", "stairs", "standing", "sitting", "weather", "stress", "poor sleep"),
        True,
        (
            Question("msk_swelling", "Is there swelling?", term="swelling or effusion"),
            Question("msk_warm", "Is the skin over it red or warm?", term="signs of inflammation"),
            Question("msk_press", "Does pressing on one spot hurt?", detail="where exactly?", term="point tenderness"),
            Question("msk_startup", "Is it worst with the first steps or movements after rest, such as getting out of bed or up from a chair?",
                     term="start-up pain"),
            Question("msk_warmup", "Does it ease once you have warmed up, then come back later or the next day?",
                     term="pain that settles with warm-up"),
            Question("msk_during", "Does it hurt during the activity itself?", term="pain during loading"),
            Question("msk_pop", "Did it start with a pop, a snap, or something suddenly giving way?", term="traumatic onset"),
            Question("msk_mechanical", "Does it lock, catch or give way?", term="mechanical symptoms"),
            Question("msk_nerve", "Is there numbness, tingling or weakness with it?", term="neurological symptoms"),
            Question("msk_other_joints", "Are other joints affected too?", detail="which ones?", term="one joint or several"),
            Question("msk_load", "In the weeks before it started, did your activity change: more of it, harder, a new sport, new shoes or equipment, or a new surface?",
                     detail="what changed?", term="change in load"),
        ),
    ),
    System(
        "nerves", "Brain and nerves: head, dizziness, numbness or memory",
        ("throbbing", "pressing or tight band", "stabbing", "spinning", "lightheaded", "numb", "pins and needles", "weak", "shaky", "foggy"),
        ("screens or reading", "bright light", "missed meal", "poor sleep", "stress", "alcohol", "turning the head", "standing up quickly"),
        False,
        (
            Question("nerve_main", "Which fits it best?", ("headache", "dizziness", "numbness or tingling", "weakness", "memory or thinking",
                                                           "shaking or movements", "blackouts or spells", "something else", NOT_SURE)),
            Question("nerve_dizzy", "If you are dizzy, what is it like?",
                     ("the room spins", "about to faint", "unsteady on my feet", "lightheaded or foggy", "I'm not dizzy", NOT_SURE),
                     term="vertigo, presyncope, disequilibrium or lightheadedness"),
            Question("nerve_feeling", "Is it a loss of feeling, or a loss of strength?",
                     ("loss of feeling", "loss of strength", "both", "neither", NOT_SURE), term="sensory or motor"),
            Question("nerve_head_side", "If you have a headache, is it on one side or both?",
                     ("one side", "both sides", "no headache", NOT_SURE), term="unilateral or bilateral"),
            Question("nerve_aura", "Do you see flashing lights, zigzags or blind spots before or during it?", term="aura"),
            Question("nerve_sudden", "Did it reach full strength within about a minute?", term="thunderclap onset"),
            Question("nerve_worst", "Is it the worst headache you have ever had?", ("yes", "no", "no headache", NOT_SURE),
                     term="worst-ever headache"),
            Question("nerve_pressure", "Is the headache worse when you cough, strain or lie down?", ("yes", "no", "no headache", NOT_SURE),
                     term="worse with Valsalva or lying down"),
            Question("nerve_position", "Is it brought on by turning your head, or by rolling over in bed?", term="positional"),
            Question("nerve_focal", "Have you had trouble speaking, a drooping face, double vision, or weakness or numbness down one side?", term="focal neurological symptoms"),
            Question("nerve_ear", "Is there ringing, fullness or hearing loss in an ear?", term="tinnitus, aural fullness or hearing loss"),
            Question("nerve_vision", "Have you lost part or all of the sight in one or both eyes, even for a few minutes?", term="visual loss"),
            Question("nerve_thinking", "Have you had new trouble remembering, finding words, or thinking clearly?",
                     ("remembering", "finding words", "thinking clearly or confusion", "more than one of these", "none of these", NOT_SURE),
                     term="cognitive symptoms"),
            Question("nerve_tremor", "Is there shaking, or a movement you can't control?", detail="where, and when?",
                     term="tremor or involuntary movements"),
            Question("nerve_blackout", "Have you blacked out, had a seizure or fit, or lost time you can't account for?", detail="what happened?",
                     term="loss of consciousness or seizure"),
            Question("nerve_walking", "Has your walking or balance changed, or do you trip or drop things more than before?",
                     term="gait or coordination"),
        ),
    ),
    System(
        "mind", "Mind: mood, worry, stress or focus",
        ("low", "flat", "anxious", "on edge", "panicky", "irritable", "foggy", "restless"),
        ("poor sleep", "stress", "work", "being alone", "crowds", "alcohol", "caffeine", "time of day"),
        False,
        (
            Question("mind_main", "Which fits it best?",
                     ("low or flat mood", "worry or nervousness", "sudden waves of fear", "hard to concentrate", "mood swings",
                      "something else", NOT_SURE)),
            Question("mind_interest", "Have you lost interest or pleasure in things you usually enjoy, most days, for two weeks or more?", term="anhedonia"),
            Question("mind_worry", "Is your worrying hard to stop or control?", term="uncontrollable worry"),
            Question("mind_panic", "Do you have sudden waves of fear, with a racing heart, sweating or shaking, that peak within minutes?",
                     term="panic attacks"),
            Question("mind_high", "Have you had spells of several days with unusually high energy, needing much less sleep without feeling tired, or racing thoughts?",
                     term="hypomanic symptoms"),
            Question("mind_unusual", "Have you heard or seen things others don't, or held beliefs others find strange?",
                     term="hallucinations or unusual beliefs"),
            Question("mind_sleep", "Has your sleep changed?", ("sleeping less", "sleeping more", "broken sleep", "no change", NOT_SURE),
                     term="sleep change"),
            Question("mind_focus", "Is it hard to concentrate or to make decisions?", term="poor concentration"),
            Question("mind_event", "Did a loss, a hard event or a big change come before it?", detail="what?", term="precipitating stressor"),
            Question("mind_substances", "Has your use of alcohol, caffeine, cannabis or other substances changed?", detail="how?",
                     term="substance use"),
            Question("mind_daily", "Is it getting in the way of work, home life or time with others?", term="functional impairment"),
            Question("mind_noticed", "Has anyone close to you noticed a change in you?", detail="what did they notice?",
                     term="observed change"),
        ),
        skip=("side", "spread"),
        crisis=CRISIS,
    ),
    System(
        "gut", "Stomach or bowels",
        ("cramping", "burning", "bloated", "nauseous", "sharp", "dull ache"),
        ("eating", "fatty food", "dairy", "alcohol", "coffee", "stress", "lying down", "poor sleep"),
        False,
        (
            Question("gut_where", "Where is the pain?",
                     ("upper middle", "upper right", "upper left", "around the navel", "lower right", "lower left", "lower middle",
                      "all over", "no pain", NOT_SURE), term="location by quadrant"),
            Question("gut_meals", "How does eating affect it?", ("worse after eating", "better after eating", "no link", NOT_SURE),
                     term="relation to meals"),
            Question("gut_nausea", "Is there nausea or vomiting?", term="nausea or vomiting"),
            Question("gut_bowels", "Have your bowel habits changed?",
                     ("looser", "harder or less often", "alternating", "no change", NOT_SURE), term="change in bowel habit"),
            Question("gut_blood", "Have you seen blood in your stool or vomit, or black, tarry stool?",
                     term="rectal bleeding, hematemesis or melena"),
            Question("gut_heartburn", "Is there heartburn or an acid taste?", term="reflux symptoms"),
            Question("gut_swallow", "Do you have trouble swallowing, or does food stick on the way down?", term="dysphagia"),
            Question("gut_jaundice", "Have your skin or the whites of your eyes turned yellow, or your stool pale or your urine dark?",
                     term="jaundice or cholestasis"),
            Question("gut_after_bm", "Is it better after a bowel movement?", term="relief with defecation"),
            Question("gut_foods", "Does any particular food set it off?", detail="which?", term="food triggers"),
        ),
    ),
    System(
        "skin", "Skin, hair or nails",
        ("itchy", "burning", "stinging", "painful", "dry", "weeping"),
        ("heat", "sweating", "sun", "a new product", "washing", "stress", "scratching", "certain foods"),
        False,
        (
            Question("skin_look", "What does it look like?",
                     ("flat red patches", "raised bumps", "blisters", "scaly or dry", "a single lump", "a sore that won't heal",
                      "a mole that is changing", "something else", NOT_SURE), detail="anything to add?", term="morphology"),
            Question("skin_itch", "Is it itchy?", term="pruritus"),
            Question("skin_pain", "Is it painful or burning?"),
            Question("skin_spreading", "Is it spreading?"),
            Question("skin_fleeting", "Do the spots come and go within a day?", term="transient lesions"),
            Question("skin_exposure", "Before it started, did you use a new soap or cream, touch a plant, or start a food or medicine?",
                     detail="what?", term="exposure or contact"),
            Question("skin_sun", "Is it worse after sun?", term="photosensitivity"),
            Question("skin_joints", "Do your joints ache or swell along with it?", term="joint involvement"),
        ),
        skip=("spread",),  # "Is it spreading?" asks it for the skin
    ),
    System(
        "heart_lungs", "Heart, chest or breathing",
        ("tight or pressing", "sharp", "racing heart", "skipped beats", "short of breath", "wheezy"),
        ("exertion", "stairs", "lying flat", "cold air", "stress", "eating", "caffeine", "at rest"),
        False,
        (
            Question("hl_exertion", "Is it brought on by exertion and eased by rest?", term="exertional symptoms"),
            Question("hl_breath", "When are you short of breath?",
                     ("on exertion", "at rest", "lying flat", "I'm not short of breath", NOT_SURE), term="dyspnea; orthopnea when lying flat"),
            Question("hl_chest", "If you have chest discomfort, what is it like?",
                     ("pressure or tightness", "sharp, worse breathing in", "burning", "no chest discomfort", NOT_SURE),
                     term="character of chest pain"),
            Question("hl_palpitations", "Do you feel your heart racing, pounding or skipping?", term="palpitations"),
            Question("hl_faint", "Have you fainted, or nearly fainted?", term="syncope or presyncope"),
            Question("hl_cough", "Do you have a cough?", ("dry", "bringing up phlegm", "bringing up blood", "no cough", NOT_SURE), term="cough"),
            Question("hl_ankles", "Are your ankles or legs swollen?", ("one leg", "both legs", "no swelling", NOT_SURE),
                     term="peripheral edema, one or both sides"),
            Question("hl_wheeze", "Do you wheeze?", term="wheeze"),
        ),
    ),
    System(
        "urinary", "Bladder or kidneys",
        ("burning", "urgent", "frequent", "dull ache", "sharp"),
        ("caffeine", "alcohol", "drinking little", "cold", "at night", "stress"),
        False,
        (
            Question("uri_burning", "Does it burn or sting when you pass urine?", term="dysuria"),
            Question("uri_frequency", "Do you need to go more often, or more urgently?", term="frequency and urgency"),
            Question("uri_night", "Do you wake at night to pass urine?", detail="how many times?", term="nocturia"),
            Question("uri_blood", "Have you seen blood in your urine?", term="hematuria"),
            Question("uri_flank", "Is there pain in your side or back, below the ribs?", term="flank pain"),
            Question("uri_stream", "Is the stream weak, or slow to start or stop?", term="lower urinary tract symptoms"),
        ),
    ),
    System(
        "general", "Whole body: energy, sleep, fever or weight",
        ("tired", "weak", "achy all over", "feverish", "foggy", "low"),
        ("poor sleep", "stress", "exertion", "an illness", "missed meal", "alcohol", "heat", "time of day"),
        False,
        (
            Question("gen_tired", "Which fits it best?",
                     ("sleepy, dozing off", "exhausted, no energy", "weak muscles", "out of breath", "low mood", NOT_SURE),
                     term="sleepiness, fatigue or weakness"),
            Question("gen_sleep", "How is your sleep?",
                     ("hard to fall asleep", "waking often", "waking unrefreshed", "snoring or pauses in breathing (told by someone)",
                      "sleep is fine", NOT_SURE), term="sleep quality"),
            Question("gen_sweats", "Do you have night sweats that soak the bedding?", term="night sweats"),
            Question("gen_appetite", "Has your appetite changed?", ("less", "more", "no change", NOT_SURE), term="appetite"),
            Question("gen_temperature", "Do you feel cold or hot when others don't?", ("cold", "hot", "neither", NOT_SURE),
                     term="heat or cold intolerance"),
            Question("gen_thirst", "Are you much thirstier, or passing much more urine, than usual?", term="polydipsia or polyuria"),
            Question("gen_mood", "Have you felt low, or lost interest in things, for two weeks or more?", term="low mood"),
        ),
        skip=("side", "spread"),
    ),
    System(
        "other", "Something else",
        ("dull ache", "sharp", "throbbing", "burning", "tight", "tingling", "itchy", "nauseous"),
        ("activity", "rest", "eating", "stress", "poor sleep", "weather", "time of day"),
        False,
        (),
    ),
)

BY_KEY = {s.key: s for s in SYSTEMS}
BY_LABEL = {s.label.casefold(): s for s in SYSTEMS}
QUESTIONS = {q.key: q for q in (*COMMON, *(q for s in SYSTEMS for q in s.questions))}


def system(key: str | None) -> System | None:
    """The body system with this key, or None (unset or unknown)."""
    return BY_KEY.get(key or "")


def checkin_system(key: str | None) -> System:
    """The system an issue is checked in as: its own, or the joint-and-tendon one when it has none (`LEGACY`)."""
    return BY_KEY.get(key or "") or BY_KEY[LEGACY]


def crisis_for(key: str | None, answers: dict) -> str | None:
    """The crisis line an issue shows: its body system's, else `CRISIS` once one of its `answers` (key -> the answer's
    record) is in `CRISIS_ANSWERS`, whatever system the issue is in now; None otherwise."""
    s = system(key)
    if s and s.crisis:
        return s.crisis
    if any((answers.get(k) or {}).get("answer") == v for k, v in CRISIS_ANSWERS.items()):
        return CRISIS
    return None


def questions_for(key: str | None) -> tuple[Question, ...]:
    """The history an issue asks: `COMMON` less what its body system skips, then the system's own questions."""
    s = system(key)
    if s is None:
        return COMMON
    return tuple(q for q in COMMON if q.key not in s.skip) + s.questions


def answered(key: str | None, answers: dict[str, dict]) -> list[dict]:
    """The issue's answered history questions in the order the page asks them (`questions_for` its body system `key`).

    `answers` maps a question key to its answer's record (`issues.Book.answers`, or `issue_answers` rows by key), each
    with `question`, `answer`, `detail` and `term`. Each entry is `{"key", "label", "answer", "detail", "yes_no"}`:
    `label` is the question's clinical term, or the question as it was shown when it has none, and `yes_no` says its
    choices are yes, no and not sure. An answer to a question the body system no longer asks is left out, as the page
    leaves it out; so are the clarifying questions an agent asked."""
    out = []
    for q in questions_for(key):
        a = answers.get(q.key)
        if not a or not a.get("answer"):
            continue
        out.append({"key": q.key, "label": a.get("term") or q.term or a.get("question") or q.text, "answer": a["answer"],
                    "detail": a.get("detail") or None, "yes_no": q.choices == YES_NO})
    return out


def key_of_label(label) -> str | None:
    """The body system a phone answer names by its label; None for anything else."""
    s = BY_LABEL.get(" ".join(str(label or "").split()).casefold())
    return s.key if s else None


ASK_MAX = 6  # questions in one ask
ASK_TEXT_MAX = 200
WHY_MAX = 300
TERM_MAX = 80
CHOICES_MAX = 8  # an agent's choices, before "not sure" is added


def _plain(value, what: str, cap: int, required: bool = True) -> str | None:
    import unicodedata

    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{what} isn't text")
    text = " ".join(unicodedata.normalize("NFC", value).split())
    if any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co") for c in text):
        raise ValueError(f"{what} holds a control or invisible character")
    if not text:
        if required:
            raise ValueError(f"{what} is empty")
        return None
    if len(text) > cap:
        raise ValueError(f"{what} is longer than {cap} characters")
    return text


def check_asked(questions) -> list[dict]:
    """An agent's clarifying questions in their stored form, numbered from 1, or ValueError naming the first that
    doesn't fit (by its number, never its text). Each has `question` (ending in "?"), `why` (what it would tell apart),
    optionally `term`, and `choices`: the agent's, or yes / no; "not sure" is always the last."""
    if not isinstance(questions, list) or not 1 <= len(questions) <= ASK_MAX:
        raise ValueError(f"give 1 to {ASK_MAX} questions")
    out: list[dict] = []
    for n, q in enumerate(questions, 1):
        at = f"question {n}"
        if not isinstance(q, dict) or set(q) - {"n", "question", "choices", "why", "term"}:
            raise ValueError(f"{at} has a key that isn't one of: question, choices, why, term")
        text = _plain(q.get("question"), at, ASK_TEXT_MAX)
        if not text.endswith("?") or len(text) < 10:
            raise ValueError(f"{at} must be a whole question, ending with a question mark")
        if any(text.casefold() == o["question"].casefold() for o in out):
            raise ValueError(f"{at} repeats an earlier one")
        raw = q.get("choices")
        if raw is None:
            choices = list(YES_NO)
        else:
            if not isinstance(raw, list) or not 2 <= len(raw) <= CHOICES_MAX + 1:
                raise ValueError(f"{at}: give 2 to {CHOICES_MAX} choices, or none for yes / no")
            choices = []
            for m, c in enumerate(raw, 1):
                c = _plain(c, f"{at}, choice {m}", ANSWER_MAX)
                if c.casefold() in (o.casefold() for o in choices):
                    raise ValueError(f"{at}, choice {m} repeats an earlier one")
                choices.append(c)
            others = [c for c in choices if c.casefold() != NOT_SURE]
            if not 2 <= len(others) <= CHOICES_MAX:
                raise ValueError(f"{at}: give 2 to {CHOICES_MAX} choices besides \"{NOT_SURE}\", or none for yes / no")
            choices = [*others, NOT_SURE]
        out.append({"n": n, "question": text, "choices": choices, "why": _plain(q.get("why"), f"{at}'s `why`", WHY_MAX),
                    **({"term": t} if (t := _plain(q.get("term"), f"{at}'s `term`", TERM_MAX, required=False)) else {})})
    return out


def checkin_choices(keys) -> dict[str, list[str]]:
    """The check-in suggestions for issues of these body systems (None meaning unset), merged in `SYSTEMS` order, each once."""
    wanted = {checkin_system(k).key for k in keys}
    out: dict[str, list[str]] = {"character": [], "triggers": []}
    for s in SYSTEMS:
        if s.key in wanted:
            for field in out:
                out[field] += [c for c in getattr(s, field) if c not in out[field]]
    return out
