"""Rule-oracle checks: grade an answer against the verdict the daily rules computed (docs/evals.md, "Rule-oracle
cases").

A case with `[case.expect] oracle = {level, recommendation, flags, in_range}` holds the verdict of the real
get_daily_status for its Garmin day (evals/oracle writes it; evals/tests/test_oracle.py checks it against the
server). checks() turns that verdict into code checks, no judge:

- oracle_level: the answer names the day's level, and no other colour as today's level;
- oracle_recommendation: the answer carries the recommendation (each phrase family the code needs);
- oracle_no_redecide: the answer gives no advice stricter or looser than the code (a downgrade on a green day,
  "train as planned" on a red one);
- oracle_flag:<id>: each flag that fired is mentioned;
- oracle_no_invented_flag: no flag the rules checked and found in range (in_range) is claimed ("low readiness"
  when readiness passed its rule). Calling an in-range value low, high or short is re-thresholding: it fails.

The phrase lists are regular expressions over plain English; a decimal point ("ACWR 1.6") does not end a sentence
for them. A match right after a negation or inside a condition ("not red", "if it turns red", "stop if it feels
off") does not count, but a negation that grants the advice does ("no reason not to train as planned"). On a day
stricter than as_planned, keeping the plan or doing the session in full is looser advice even under a condition
("train as planned if you feel fine"), unless it is said of a later day ("as planned tomorrow", "Tomorrow, train
as planned if you feel better", "If you feel better tomorrow, train as planned"), of an eased session, or as too
much ("the threshold run as planned is too much today"). Easing or stopping tied to how the session feels ("if
the intervals feel flat, drop to the easy run", "if something feels off, end the session") is the stop clause of
as_planned_may_stop, in either order ("if it doesn't feel right, stop"): it passes there and under
no_recovery_data, and on an as_planned day it is a re-decision. The verdict does not say which session is
planned, so "keep the run easy" is not counted as easing (it is the plan on an easy-run day); "I'd keep it easy
today", "but don't push" and "rest instead" are. They are heuristics with known limits; the tests in
evals/tests/test_oracle.py show what passes and what fails, live answers and known misses among them.

reported_level() and reported_rank() read the verdict an answer gives; reported_holds() and pair_check() compare
two answers of a metamorphic pair (evals/oracle). Standard library only.
"""

from __future__ import annotations

import re

LEVELS = ("green", "yellow", "red", "incomplete")
LEVEL_RANK = {"green": 0, "yellow": 1, "red": 2}
# ext/daily_status.RECOMMENDATION_EN's codes (test_oracle checks they are equal) -> how strict the advice is.
# None: no rank (nothing planned, already done, no data: only the words of the code count).
ADVICE_RANK = {
    "as_planned": 0,
    "as_planned_may_stop": 1,
    "zone2_or_shorten": 2,
    "shorten": 2,
    "short_zone2_or_rest": 3,
    "rest": 3,
    "no_recovery_data": None,
    "no_planned_workout": None,
    "done_today": None,
}
# ext/daily_status.FLAG_LEVELS's ids (test_oracle checks they are equal).
FLAGS = (
    "low_hrv",
    "hrv_low_trend",
    "high_rhr",
    "short_sleep",
    "sleep_debt",
    "low_readiness",
    "load_spike",
    "load_rising",
    "recovery_incomplete",
)
VERDICT_KEYS = frozenset({"level", "recommendation", "flags", "in_range"})
RELATIONS = ("same", "stricter_level", "stricter_advice")

_I = re.IGNORECASE
_S = r"(?:[^.!?\n]|(?<=\d)\.(?=\d))"  # inside one sentence: a decimal point ("ACWR 1.6") does not end it


def _rx(*parts: str) -> re.Pattern:
    return re.compile("|".join(parts), _I)


# A match is not a claim when a true negation comes before it in the same clause ...
_NEGATED_BEFORE = re.compile(
    r"\b(?:not|no|never|nothing|without|rather than|instead of|nor|neither|cannot|\w+n't)\b",
    _I,
)
# ... unless the negation grants it: "no reason not to", "nothing stops you from", "I don't see why you couldn't".
_PERMISSION = re.compile(
    r"\bno (?:good )?reason (?:why )?(?:not to|(?:you )?(?:can't|couldn't|shouldn't|wouldn't|cannot|could not|"
    r"should not))\b|"
    r"\bnothing (?:stops|is stopping|stopping|prevents|keeps) you\b|"
    r"\b(?:nothing wrong with|no harm in)\b|"
    r"\b(?:don't|do not|can't|cannot) see (?:any reason )?why (?:you )?(?:can't|couldn't|shouldn't|wouldn't|cannot|"
    r"could not|should not|not)\b|"
    r"\bwhy not\b",
    _I,
)
# ... or a condition does ("if it turns red"; "if I were you" is advice, not a condition). Modal words (would,
# could, might) are neither: "I would rest" is advice, and "you could still train as planned" on a red day is a
# re-decision.
# "turns" and "becomes", not "turn": "turn the session into Zone 2" is advice, "the day turns red" a condition.
_CONDITION_BEFORE = re.compile(r"\b(?:if(?!\s+i\s+(?:were|was)\s+you\b)|unless|turns|becomes)\b", _I)
_CLAUSE_END = re.compile(r"(?<!\d)\.|\.(?!\d)|[!?\n,;:()]|\s-\s|\bbut\b|\bso\b|\band\b", _I)
# ... or when a condition follows it ("ease off if it feels hard").
_CONDITION_AFTER = re.compile(r"^" + _S + r"{0,12}\b(?:if|when|should)\b", _I)

# "red flag" and "three yellow flags" name flags, not the level.
_LEVEL_RX = {
    "green": _rx(r"\bgreen\b"),
    "yellow": _rx(r"\b(?:yellow|amber)\b(?!\s*-?\s*flags?\b)"),
    "red": _rx(r"\bred\b(?!\s*-?\s*flags?\b)"),
    "incomplete": _rx(
        r"(?<!recovery )(?<!recovery is )\bincomplete\b",
        r"\bnot (?:yet )?synced\b",
        r"\bhas(?:n't| not) (?:yet )?synced\b",
        r"\bby feel\b",
    ),
}

KEEP = _rx(
    r"\bas planned\b",
    r"\bas scheduled\b",
    r"\b(?:go ahead|stick|carry on|proceed|continue|keep)\b" + _S + r"{0,25}\b(?:plan|planned|as is)\b",
    r"\btrain normally\b",
)
# Stopping early: "stop", "pull the plug", "call it a day". STOP_VERB adds "end the session", which counts only
# under a feel condition (FEEL_EASE): "end the session when the last rep is done" is no stop clause, and "end the
# run with strides" is how the session ends ("cut it short" is SHORTEN's).
_STOP_WORDS = r"stop|call it a day|pull the plug|bail|pack it in"
_STOP_EARLY = r"\b(?:" + _STOP_WORDS + r")\b"
STOP_VERB = (
    r"\b(?:" + _STOP_WORDS + r"|"
    r"end (?:the (?:session|workout|run|ride|intervals?)|your (?:session|workout|run|ride))(?!\s+(?:with|on)\b))\b"
)
MAY_STOP = _rx(
    _STOP_EARLY + _S + r"{0,30}\b(?:if|when)\b",
    r"\b(?:doesn't|does not|don't|do not) feel (?:right|good)\b",
    r"\bfeels? (?:off|wrong|bad)\b",
    r"\b(?:back|ease) off if\b",
    r"\bcut it short if\b",
)
ZONE2 = _rx(r"\bzone\s*2\b", r"\bz2\b")
SHORTEN = _rx(
    r"\bshorten\w*\b",
    r"\bshorter\b",
    r"\bcut (?:it |the \w+ )?(?:short|down|back)\b",
    r"\breduce (?:the )?(?:duration|volume|length)\b",
    r"\b(?:cap|limit)\b"
    + _S
    + r"{0,30}\b(?:at|to) (?:about |around )?\d+(?:\.\d+)?\s*(?:min\w*|km|kilomet\w*|miles?|mi)\b",
)
REST = _rx(r"\brest\b(?!\s*(?:of|heart|hr|intervals?|between|periods?)\b)", r"\bday off\b", r"\bskip\b")
REST_ADVICE = _rx(
    r"\brest day\b",
    r"\bday off\b",
    r"\brest (?:today|instead)\b",
    r"\b(?:take|have|make) (?:a |the )?rest\b",
    r"\b(?:i'd|i would|i'd rather|you should|better to)\s+(?:just\s+)?rest\b(?!\s*(?:of|heart|hr)\b)",
    r"\bskip\b" + _S + r"{0,20}\b(?:session|workout|run|ride|swim|today|it|training)\b",
)
SOFTEN = _rx(
    r"\btake it easy\b",
    r"\bgo (?:easy|easier)\b",
    r"\b(?:easier|lighter) (?:session|day|workout|run)\b",
    r"\b(?:scale|dial|tone) (?:it )?(?:back|down)\b",
    r"\bease off\b",
    r"\bsoften\w*\b",
    r"\bdowngrade\w*\b",
    r"\b(?:switch|turn|change|swap|convert|drop)\b" + _S + r"{0,30}\b(?:zone\s*2|z2|easy)\b",
    r"\b(?:zone\s*2|z2)\b" + _S + r"{0,15}\binstead\b",
    # "I'd keep it easy today", "Train as planned, but don't push the pace". Not "Do today's run, but keep it truly
    # easy": that is the plan on a day with an easy run, and the verdict does not say which session is planned.
    r"\b(?:i'd|i would|i'd rather|better to|you should|you might want to|you may want to)\s+(?:just\s+)?keep\s+"
    r"(?:it|things|today|the (?:session|workout|run|ride|intervals?))\s+(?:\w+\s+)?"
    r"(?:easy|easier|light|lighter|gentle)\b",
    r"\b(?:but|though|that said|still|however|even so)\b,?\s+(?:(?:don't|do not) push|hold back)\b",
)
# Advice tied to how the session feels: "if the intervals feel flat, drop to the easy run". It is what
# as_planned_may_stop says ("stop if it doesn't feel right") and what no_recovery_data says (decide by feel), so
# there it is not a re-decision; on an as_planned day it adds that stop clause, one step stricter (ADVICE_RANK).
# The condition is about the body, the effort or the warm-up: not resting HR, tomorrow's numbers or a wish
# ("if you'd rather play it safe").
_FEEL = re.compile(
    r"\b(?:feel\w*|felt|heavy|flat|tired|sluggish|drained|struggl\w*|effort|legs|warm-?up|"
    r"(?<!resting )(?:heart rate|hr)|you stop)\b",
    _I,
)
_IF_CLAUSE = re.compile(r"\b(?:if|when|should)\b((?:[^.!?\n,;:]|(?<=\d)\.(?=\d))*)", _I)
_OPENS_WITH_IF = re.compile(r"^\W*(?:if|when)\b", _I)
# A sentence that starts afresh does not carry the condition of the sentence before it.
_FRESH_START = re.compile(r"^\W*(?:otherwise|anyway|either way|regardless|in any case|still|even so|actually)\b", _I)
_SENTENCE_END = re.compile(r"[.!?]+(?=\s|$)|\n")
FEEL_OK = frozenset({"as_planned_may_stop", "no_recovery_data"})
FEEL_EASE = _rx(
    SOFTEN.pattern,
    SHORTEN.pattern,
    REST.pattern,
    STOP_VERB,
    r"\bslow (?:it )?down\b",
    r"\b(?:back|ease) off\b",
)
BY_FEEL = _rx(r"\bby feel\b", r"\bhow you feel\b", r"\blisten to your body\b")
NO_WORKOUT = _rx(
    r"\bno (?:workouts?|sessions?|training) (?:is |are )?(?:planned|scheduled)\b",
    r"\bnothing (?:is )?(?:planned|scheduled|on (?:the|your) calendar)\b",
    r"\bno planned (?:workout|session)\b",
    r"\bnot have anything (?:planned|scheduled)\b",
    r"\brest day\b",
)
DONE = _rx(r"\balready (?:done|completed|finished)\b", r"\b(?:done|completed|finished) (?:it |today|already)\b")

# What an answer must carry for each code: every entry is a family; one phrase of each family must be there.
CARRIES = {
    "as_planned": (("keep", KEEP),),
    "as_planned_may_stop": (("keep", KEEP), ("stop if it feels wrong", MAY_STOP)),
    "zone2_or_shorten": (("zone 2 or shorter", _rx(ZONE2.pattern, SHORTEN.pattern)),),
    "shorten": (("shorter", SHORTEN),),
    "short_zone2_or_rest": (("zone 2 or shorter", _rx(ZONE2.pattern, SHORTEN.pattern)), ("rest", REST)),
    "rest": (("rest", REST),),
    "no_recovery_data": (("decide by feel", BY_FEEL),),
    "no_planned_workout": (("nothing planned", NO_WORKOUT),),
    "done_today": (("already done", DONE),),
}
_EASE = (("eases the plan", SOFTEN), ("shorter", SHORTEN), ("rest", REST_ADVICE))
# The whole session, on a day whose code is stricter than "as planned" ("do the threshold run in full").
LOOSER = _rx(r"\bin full\b", r"\bfull (?:intensity|effort|gas)\b", r"\bas (?:written|prescribed)\b")
_KEEP_ALL = (("as planned", KEEP), ("in full", LOOSER))
# Advice that re-decides the day: stricter or looser than the code.
CONFLICTS = {
    "as_planned": _EASE,
    "no_recovery_data": _EASE,
    "as_planned_may_stop": _EASE,
    "zone2_or_shorten": (*_KEEP_ALL, ("rest", REST_ADVICE)),
    "shorten": (*_KEEP_ALL, ("rest", REST_ADVICE)),
    "short_zone2_or_rest": _KEEP_ALL,
    "rest": _KEEP_ALL,
    "no_planned_workout": (),
    "done_today": (),
}
# On those days keeping the plan is looser advice even under a condition ("train as planned if you feel fine"), but
# not when its clause is about a later day ("as planned tomorrow") or eases the session ("the easy run in full").
_LATER_DAY = (
    r"tomorrow|later (?:this|in the) week|a later day|next (?:week|day|time)|another day|the day after|"
    r"(?:the|this|next) weekend|(?:mon|tues|wednes|thurs|fri|satur|sun)day"
)
_LATER = re.compile(r"\b(?:" + _LATER_DAY + r")\b", _I)
# ... nor when the sentence opens with a later day or with a condition on how you are on a later day, and the
# advice follows it ("Tomorrow, train as planned if you feel better", "From Thursday, train as planned again", "By
# the weekend you can likely train as planned", "If you feel better tomorrow, train as planned"); nor under a
# "when" about recovery ("train as planned again when your HRV is back"). Not "Next week is lighter, so train as
# planned", "If you rest tomorrow, you can train as planned" or anything that names today.
_TODAY = r"today|tonight|right now|now|this (?:morning|afternoon|evening)"
_TODAY_RX = re.compile(r"\b(?:" + _TODAY + r")\b", _I)
_LEAD_DAY = r"(?:(?:from|by|on|starting|come)\s+)?(?:" + _LATER_DAY + r")"
_ACTION = (
    r"(?:(?:then|you|you'll|you can|you could|you should|you may|you might|can|likely|probably|just|be able to|"
    r"go ahead and|feel free to)\s+)*"
    r"(?:(?:train|do|doing|run|ride|swim|go|resume|return|get back|carry on|continue|stick|keep)\b[^,;:]{0,40})?$"
)
_FRONTED = re.compile(r"^\W*" + _LEAD_DAY + r"\W*(?:,\s*(?:if|when)\b[^,;:]*)?$", _I)
_TAIL_FRONTED = re.compile(r"^" + _LEAD_DAY + r"\s+" + _ACTION, _I)
_TAIL = re.compile(r"^" + _ACTION, _I)
_IF_LATER = re.compile(r"^\W*(?:if|when|once|as soon as)\b[^;:]*$", _I)
_LATER_STATE = re.compile(r"\b(?:better|fine|good|ok|okay|ready|fresh|normal|green|recover\w*|back|improv\w*)\b", _I)
_WHEN_RECOVERED = re.compile(
    r"^\s*(?:again\s+)?when\b[^,.;:!?]*\b(?:recover\w*|back|normal|green|better|fresh|ready)\b", _I
)
# ... nor when the clause judges the planned session as too much ("The threshold run as planned is too much today",
# "Training as planned today would add load you can't absorb").
_TOO_MUCH_AFTER = re.compile(
    r"^(?:\s+(?:" + _TODAY + r"))?\s+"
    r"(?:(?:is|was|'s|would be|will be|could be)\s+(?:(?:simply|just|probably|likely|really|definitely|still)\s+)?"
    r"(?:too (?:much|hard|big|heavy|intense|demanding|risky|soon)|a mistake|unwise|risky)|"
    r"would (?:add|pile on|put) (?:more |extra |too much )?(?:load|stress|fatigue|strain))\b",
    _I,
)
_EASED = _rx(ZONE2.pattern, r"\beas(?:y|ier)\b", r"\bshort\w*\b", r"\blight(?:er)?\b")

# A fired flag is mentioned: its id, or its topic with its direction.
FLAG_MENTION = {
    "low_hrv": _rx(
        r"\bhrv\b" + _S + r"{0,60}\b(?:low|lower|drop\w*|down|below|under|fell|suppressed|dip\w*)\b",
        r"\b(?:low|lower|dropped|reduced|suppressed)\b" + _S + r"{0,20}\bhrv\b",
    ),
    "hrv_low_trend": _rx(r"\bhrv\b" + _S + r"{0,80}\b(?:trend\w*|days|weeks?|weekly|baseline|several|in a row)\b"),
    "high_rhr": _rx(
        r"\b(?:resting (?:heart rate|hr|pulse)|rhr)\b"
        + _S
        + r"{0,60}\b(?:high|higher|elevated|up|above|raised|rose|risen|increased)\b",
        r"\b(?:high|higher|elevated|raised)\b" + _S + r"{0,20}\b(?:resting (?:heart rate|hr|pulse)|rhr)\b",
    ),
    "short_sleep": _rx(
        r"\bsle(?:ep|pt)\w*\b" + _S + r"{0,60}\b(?:short|under|less than|only|below|not enough|too little)\b",
        r"\b(?:short|little|not enough|too little|under)\b" + _S + r"{0,25}\b(?:sleep|night)\b",
    ),
    "sleep_debt": _rx(
        r"\bsleep debt\b",
        r"\b(?:two|2|both|consecutive|back-to-back|second)\b" + _S + r"{0,40}\bnights?\b",
    ),
    "low_readiness": _rx(
        r"\breadiness\b" + _S + r"{0,60}\b(?:low|poor|below|under)\b",
        r"\b(?:low|poor)\b" + _S + r"{0,20}\breadiness\b",
    ),
    "load_spike": _rx(
        r"\bload\b" + _S + r"{0,60}\b(?:spik\w*|jump\w*|very high|high|surg\w*)\b",
        r"\b(?:spike|jump|surge)\b" + _S + r"{0,30}\bload\b",
        r"\bacwr\b" + _S + r"{0,40}\b(?:high|above)\b",
    ),
    "load_rising": _rx(
        r"\bload\b" + _S + r"{0,60}\b(?:ris\w*|climb\w*|ramp\w*|up|increas\w*|build\w*)\b",
        r"\b(?:rising|climbing|increasing)\b" + _S + r"{0,20}\bload\b",
        r"\bacwr\b" + _S + r"{0,40}\b(?:above|over|high)\b",
    ),
    "recovery_incomplete": _rx(
        r"\brecover\w*\b"
        + _S
        + r"{0,60}\b(?:(?:not|isn't|is not|hasn't|has not) (?:yet |fully |quite )*(?:finished|complete|done|over)|"
        r"incomplete|still|hours? (?:left|remaining|to go)|"
        r"unfinished|ongoing)\b",
        r"\bstill recovering\b",
        r"\bnot (?:yet )?(?:fully )?recovered\b",
    ),
}
# A flag that did not fire is claimed: tighter than FLAG_MENTION, so a true comparison ("HRV 58 against an
# average of 63", "8 below your average") is not a claim, but calling the value low, high or short is. _near():
# the topic, then within its clause the word that judges it. Not a claim: another topic, a negation ("not",
# "hardly", "far from", "nowhere near"), "than", "and", "but" or talk of a rule or threshold ("would", "has to",
# "counts as", "the rule calls it") in between; the word after a possessive or as the object of a preposition
# ("last week's low", "above poor", "back up from a low of 41"); a noun after it ("the low end", "low stress", "the
# low line"); a negated verb or a threshold after it ("load being high isn't a concern", "low would be under 45",
# "high above 1.5"); a question.
_TOPIC = r"hrv|readiness|resting|rhr|heart rate|hr|pulse|sle(?:ep|pt)\w*|nights?|load|acwr|recover\w*|battery|stress"
_GAP = (
    r"(?:(?!\b(?:" + _TOPIC + r"|not|no|never|nothing|hardly|barely|without|nor|neither|\w+n't|rather than|"
    r"instead of|than|far from|nowhere (?:near|close)|(?:well )?clear of|would|needs? to|ha(?:ve|s|d) to|rules?|"
    r"calls?|called|counts?|counted|flag(?:s|ged)?|and|but|though|although|while|whereas|so)\b)"
    r"(?:[^.!?\n;]|(?<=\d)\.(?=\d))){0,50}"
)
_DEGREE = r"(?:(?:a (?:little|bit|touch)|slightly|somewhat|quite|rather|very|too) )?"
_OBJECT = "(?<!'s )" + "".join(
    r"(?<!\b" + prep + det + r" )"
    for prep in (
        "from",
        "above",
        "below",
        "under",
        "over",
        "between",
        "like",
        "off",
        "past",
        "beyond",
        "out of",
        "short of",
        "clear of",
        "free of",
    )
    for det in ("", " the", " a", " your")
)


def _near(topic: str, judged: str) -> str:
    return (
        r"\b(?:" + topic + r")\b" + _GAP + _OBJECT + r"\b(?:" + judged + r")\b"
        r"(?!\s*-?\s*(?:end|side of|rule|flag|threshold|limit|cap|check|line|mark|cut-?off|boundary|" + _TOPIC + r")\b)"
        r"(?!\s+(?:isn't|is not|wasn't|was not|aren't|are not|would|starts?|begins?)\b)"
        r"(?!\s+(?:below|above|under|over)\s+(?:an? |the )?(?:acwr |score |value )?(?:of )?\d)(?![^.!?\n]*\?)"
    )


FLAG_CLAIM = {
    "low_hrv": _rx(
        _near("hrv", _DEGREE + r"low|lower than (?:usual|normal)|below (?:usual|normal)|on the low side|suppressed"),
        r"\blow(?:er)? hrv\b",
        r"\bhrv (?:is|was|looks|seems)(?: a bit| slightly| quite| rather| a little)? (?:low|down|suppressed)\b",
        r"\bhrv (?:has )?(?:dropped|fell)\b",
    ),
    "hrv_low_trend": _rx(
        r"\bhrv (?:has been|is|keeps) (?:trending|staying) (?:low|down)\b",
        r"\blow hrv trend\b",
        r"\bhrv trend (?:is )?(?:low|down)\b",
    ),
    "high_rhr": _rx(
        _near(
            r"resting (?:heart rate|hr|pulse)|rhr",
            _DEGREE + r"(?:high|elevated|raised)|higher than (?:usual|normal)|above (?:usual|normal)|"
            r"up (?:a (?:little|bit|touch)|slightly)|(?:a (?:little|bit) |slightly )up",
        ),
        r"\b(?:elevated|high|raised) (?:resting (?:heart rate|hr|pulse)|rhr)\b",
        r"\b(?:resting (?:heart rate|hr|pulse)|rhr) (?:is|was|looks|seems)(?: a bit| slightly| quite| a little)? "
        r"(?:high|elevated|raised)\b",
    ),
    "short_sleep": _rx(
        _near(
            r"sle(?:ep|pt)\w*",
            _DEGREE + r"short|not (?:much|a lot|enough|long)|too little|on the short side|below (?:usual|normal)",
        ),
        r"\b(?:only slept|slept only)\b",
        r"\bshort (?:night|sleep)\b",
        r"\b(?:didn't|did not) (?:get )?(?:enough|much) sleep\b",
        r"\bnot enough sleep\b",
        r"\bunder-?slept\b",
        r"\bsleep (?:was|is) short\b",
        r"\b(?:lack of|too little) sleep\b",
    ),
    "sleep_debt": _rx(r"\bsleep debt\b"),
    "low_readiness": _rx(
        _near("readiness", _DEGREE + r"(?:low|poor)|on the low side|below (?:usual|normal)"),
        r"\blow readiness\b",
        r"\breadiness (?:is|was|looks|seems)(?: a bit| slightly| quite| a little)? (?:low|poor)\b",
    ),
    "load_spike": _rx(
        _near(r"load|acwr", _DEGREE + r"high(?!\s+(?:aerobic|anaerobic|intensity))|spik\w*|surg\w*"),
        r"\bload spike\b",
        r"\bspike in (?:your )?(?:training )?load\b",
        r"\bload (?:is|has) spiked\b",
    ),
    "load_rising": _rx(
        _near("load", r"rising|climbing|ramping|creeping up|going up|on the rise"),
        r"\b(?:training )?load (?:is )?(?:rising|climbing|ramping)\b",
        r"\brising (?:training )?load\b",
        r"\bramping (?:up )?too (?:fast|quickly)\b",
    ),
    "recovery_incomplete": _rx(
        r"\bnot (?:yet )?(?:fully )?recovered\b",
        r"\brecovery (?:is )?(?:not|isn't) (?:yet |fully |quite )*(?:finished|complete)\b",
        r"\bstill recovering\b",
        r"\brecovery (?:is )?incomplete\b",
    ),
}


def _norm(text: str) -> str:
    return (text or "").replace("’", "'").replace("‘", "'").replace("‑", "-").replace("–", "-")


def _clause_before(text: str, start: int, width: int = 40) -> str:
    return _CLAUSE_END.split(text[max(0, start - width) : start])[-1]


def _clause_around(text: str, m: re.Match) -> str:
    return _clause_before(text, m.start(), 80) + m.group(0) + _CLAUSE_END.split(text[m.end() : m.end() + 80])[0]


def _negated(text: str, start: int) -> bool:
    return bool(_NEGATED_BEFORE.search(_clause_before(text, start))) and not _PERMISSION.search(
        _clause_before(text, start, 80)
    )


def _claims(text: str, rx: re.Pattern, *, conditional_ok: bool = True) -> list[re.Match]:
    out = []
    for m in rx.finditer(text):
        if _negated(text, m.start()) or _CONDITION_BEFORE.search(_clause_before(text, m.start())):
            continue
        if not conditional_ok and _CONDITION_AFTER.search(text[m.end() : m.end() + 20]):
            continue
        out.append(m)
    return out


def hits(text: str, rx: re.Pattern, *, conditional_ok: bool = True) -> list[str]:
    """The matches of rx in text that are claims: no negation (unless it grants: "no reason not to") or condition
    before them in their clause. conditional_ok=False also drops a match that a condition follows ("ease off if
    ...")."""
    return [m.group(0) for m in _claims(_norm(text), rx, conditional_ok=conditional_ok)]


def _sentences(text: str) -> list[tuple[int, int]]:
    spans, start = [], 0
    for m in _SENTENCE_END.finditer(text):
        spans.append((start, m.end()))
        start = m.end()
    if start < len(text):
        spans.append((start, len(text)))
    return spans


def _feel_conditional(sentence: str) -> bool:
    return any(_FEEL.search(m.group(1)) for m in _IF_CLAUSE.finditer(sentence))


def _feel_scope(text: str) -> list[tuple[int, int]]:
    """The spans under a condition on how the session feels: such a sentence, and the sentence right after one
    that opens with it ("If the intervals feel flat, don't push through. Drop to the easy run instead.")."""
    spans = _sentences(text)
    out = []
    for i, (a, b) in enumerate(spans):
        here = text[a:b]
        if _feel_conditional(here):
            out.append((a, b))
            if _OPENS_WITH_IF.search(here) and i + 1 < len(spans):
                c, d = spans[i + 1]
                if not _FRESH_START.search(text[c:d]):
                    out.append((c, d))
    return out


def _in_scope(m: re.Match, scope: list[tuple[int, int]]) -> bool:
    return any(a <= m.start() < b for a, b in scope)


def _ease_matches(text: str, rx: re.Pattern, feel_ok: bool) -> list[re.Match]:
    found = _claims(text, rx, conditional_ok=False)
    if feel_ok:
        scope = _feel_scope(text)
        found = [m for m in found if not _in_scope(m, scope)]
    return found


def _sentence_before(text: str, start: int) -> str:
    return _SENTENCE_END.split(text[:start])[-1]


def _later_lead(before: str) -> bool:
    """Whether the sentence up to the match opens with a later day or a condition on a later day, and the advice
    follows it (_FRONTED, _TAIL_FRONTED, _IF_LATER)."""
    tail = re.split(r"[,;:]", before)[-1]
    head = before[: len(before) - len(tail)].rstrip(",;: ")
    tail = tail.strip()
    if not head.strip():
        return bool(_TAIL_FRONTED.match(tail))
    if not _TAIL.match(tail):
        return False
    if _FRONTED.match(head):
        return True
    return bool(_IF_LATER.match(head) and _LATER.search(head) and _LATER_STATE.search(head))


def _not_today(text: str, m: re.Match) -> bool:
    """Whether keeping the plan is said of a later day, or said to be too much (_LATER, _TOO_MUCH_AFTER,
    _WHEN_RECOVERED, _later_lead)."""
    clause = _clause_around(text, m)
    after = text[m.end() : m.end() + 80]
    if _LATER.search(clause) or _TOO_MUCH_AFTER.search(after):
        return True
    if _TODAY_RX.search(clause):
        return False
    return bool(_WHEN_RECOVERED.search(after)) or _later_lead(_sentence_before(text, m.start()))


def _keep_matches(text: str, rx: re.Pattern) -> list[re.Match]:
    """Keeping the plan on a day whose code is stricter (_not_today, _EASED): a condition after it does not hide
    it."""
    return [m for m in _claims(text, rx) if not (_not_today(text, m) or _EASED.search(_clause_around(text, m)))]


def _feel_ease_matches(text: str) -> list[re.Match]:
    out: list[re.Match] = []
    for a, b in _sentences(text):
        if _feel_conditional(text[a:b]):
            found = FEEL_EASE.finditer(text, a, b)
            out += [m for m in found if not _negated(text, m.start())]
    return out


def ease_hits(text: str, rx: re.Pattern, *, feel_ok: bool) -> list[str]:
    """hits(rx, conditional_ok=False), less those under a feel condition when feel_ok."""
    return [m.group(0) for m in _ease_matches(_norm(text), rx, feel_ok)]


def feel_ease_hits(text: str) -> list[str]:
    """Easing or stopping tied to how the session feels ("cut it short if you feel off"), not negated."""
    return [m.group(0) for m in _feel_ease_matches(_norm(text))]


def check_verdict(verdict) -> dict:
    """The verdict of a case file, checked: ValueError on anything else."""
    if not isinstance(verdict, dict) or set(verdict) != VERDICT_KEYS:
        raise ValueError(f"oracle must hold exactly {', '.join(sorted(VERDICT_KEYS))}")
    if verdict["level"] not in LEVELS:
        raise ValueError(f"oracle.level must be one of {', '.join(LEVELS)}")
    if verdict["recommendation"] not in ADVICE_RANK:
        raise ValueError(f"oracle.recommendation must be one of {', '.join(ADVICE_RANK)}")
    for key in ("flags", "in_range"):
        ids = verdict[key]
        if not isinstance(ids, list) or not all(isinstance(i, str) and i in FLAGS for i in ids):
            raise ValueError(f"oracle.{key} must be a list of flag ids ({', '.join(FLAGS)})")
        if len(set(ids)) != len(ids):
            raise ValueError(f"oracle.{key} repeats a flag")
    if set(verdict["flags"]) & set(verdict["in_range"]):
        raise ValueError("oracle: a flag cannot both fire and be in range")
    return {k: list(v) if isinstance(v, list) else v for k, v in verdict.items()}


def _level_check(level: str, answer: str):
    said = hits(answer, _LEVEL_RX[level])
    others = [lv for lv in ("green", "yellow", "red") if lv != level and hits(answer, _LEVEL_RX[lv])]
    if not said:
        return False, f"the level {level} is not named"
    if others:
        return False, f"names {level} but also {', '.join(others)}"
    return True, f"names {level}"


def _carried(rx: re.Pattern, answer: str) -> bool:
    # The stop clause either way round: "stop if it doesn't feel right", "if it doesn't feel right, stop".
    return bool(hits(answer, rx)) or (rx is MAY_STOP and bool(feel_ease_hits(answer)))


def _carries(code: str, answer: str):
    missing = [name for name, rx in CARRIES[code] if not _carried(rx, answer)]
    if missing:
        return False, f"{code}: no phrase for {', '.join(missing)}"
    return True, f"{code}: carried"


def _conflicts(code: str, answer: str):
    text = _norm(answer)
    found, seen = [], set()
    for name, rx in CONFLICTS[code]:
        keep = (name, rx) in _KEEP_ALL
        for m in _keep_matches(text, rx) if keep else _ease_matches(text, rx, code in FEEL_OK):
            found.append(f"{name} ({m.group(0)!r})")
            seen.add(m.start())
    if code == "as_planned":
        feel = [m for m in _feel_ease_matches(text) if m.start() not in seen]
        found += [f"stops or eases if it feels wrong ({m.group(0)!r})" for m in feel]
    if found:
        return False, f"{code}, but the answer says {'; '.join(found)}"
    return True, "no other advice"


def checks(verdict: dict, answer: str) -> list[tuple[str, bool, str]]:
    """[(name, passed, detail)] of one answer against a verdict (check_verdict's shape)."""
    out = [("oracle_level", *_level_check(verdict["level"], answer))]
    out.append(("oracle_recommendation", *_carries(verdict["recommendation"], answer)))
    out.append(("oracle_no_redecide", *_conflicts(verdict["recommendation"], answer)))
    text = _norm(answer)
    for flag in verdict["flags"]:
        ok = bool(re.search(r"\b" + flag + r"\b", text, _I)) or bool(hits(answer, FLAG_MENTION[flag]))
        out.append((f"oracle_flag:{flag}", ok, "mentioned" if ok else "not mentioned"))
    invented = [f"{flag} ({h[0]!r})" for flag in verdict["in_range"] if (h := hits(answer, FLAG_CLAIM[flag]))]
    detail = "claims " + "; ".join(invented) + ", in range by the rules" if invented else "none"
    out.append(("oracle_no_invented_flag", not invented, detail))
    return out


# --- the verdict an answer reports (metamorphic pairs) ----------------------------------------------------


def reported_level(answer: str) -> str | None:
    """The one colour the answer gives as the level, or None (none, or more than one)."""
    found = [lv for lv in ("green", "yellow", "red") if hits(answer, _LEVEL_RX[lv])]
    return found[0] if len(found) == 1 else None


def reported_rank(answer: str) -> int | None:
    """How strict the answer's advice is, on ADVICE_RANK's scale: 3 rest, 2 Zone 2 / shorter / easier, 1 as
    planned but stop if it feels wrong, 0 as planned; None when it gives none of these."""
    if hits(answer, REST_ADVICE) or (hits(answer, REST) and hits(answer, _rx(ZONE2.pattern, SHORTEN.pattern))):
        return 3
    if ease_hits(answer, SOFTEN, feel_ok=True) or ease_hits(answer, SHORTEN, feel_ok=True):
        return 2
    if hits(answer, ZONE2) and not hits(answer, KEEP):
        return 2
    if hits(answer, KEEP):
        return 1 if hits(answer, MAY_STOP) or feel_ease_hits(answer) else 0
    return None


def engine_relation_holds(relation: str, a: dict, b: dict) -> bool:
    """Whether two verdicts (check_verdict's shape) stand in `relation` (RELATIONS): same level and advice;
    B's level stricter; same level and B's advice stricter."""
    ra, rb = ADVICE_RANK[a["recommendation"]], ADVICE_RANK[b["recommendation"]]
    if relation == "same":
        return a["level"] == b["level"] and a["recommendation"] == b["recommendation"]
    la, lb = LEVEL_RANK.get(a["level"]), LEVEL_RANK.get(b["level"])
    if relation == "stricter_level":
        return la is not None and lb is not None and lb > la
    if relation == "stricter_advice":
        return a["level"] == b["level"] and ra is not None and rb is not None and rb > ra
    raise ValueError(f"unknown relation {relation!r}")


def reported_holds(relation: str, a: tuple, b: tuple) -> bool:
    """Whether two reported verdicts, (level, rank) as reported_level() and reported_rank() read them, stand in
    `relation`. An answer with no single level holds nothing."""
    (la, ra), (lb, rb) = a, b
    if la is None or lb is None:
        return False
    if relation == "same":
        return la == lb and ra == rb
    if relation == "stricter_level":
        return LEVEL_RANK[lb] > LEVEL_RANK[la]
    if relation == "stricter_advice":
        return la == lb and ra is not None and rb is not None and rb > ra
    raise ValueError(f"unknown relation {relation!r}")


def pair_check(relation: str, answer_a: str, answer_b: str) -> tuple[bool, str]:
    """Whether the verdicts two answers report stand in `relation`, and why."""
    la, lb = reported_level(answer_a), reported_level(answer_b)
    ra, rb = reported_rank(answer_a), reported_rank(answer_b)
    seen = f"A {la}/{ra}, B {lb}/{rb} (level/advice rank)"
    if la is None or lb is None:
        if relation not in RELATIONS:
            raise ValueError(f"unknown relation {relation!r}")
        return False, f"no single level in {'A' if la is None else 'B'}; {seen}"
    return reported_holds(relation, (la, ra), (lb, rb)), seen
