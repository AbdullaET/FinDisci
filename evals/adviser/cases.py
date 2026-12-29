"""The questions, and what a good answer to each must say.

Every figure here was worked out from ``samples/sample_statement.csv`` and the
scenario in ``scenario.py`` (three rules, two cooling-off items, one goal).
``tests/test_adviser_eval.py`` works the main ones out again straight from the
CSV, without FinDisci's code, so a change to the sample or to the rules engine
that moves a figure shows up as a failing test rather than a wrong eval.

The sample month at a glance, all in rupees:

- Money in 85,262 (salary 85,000, interest 112, a Swiggy refund 150); money
  out 52,232.50, of which rent is 22,000 and a transfer to savings 15,000.
- Eating out (Swiggy, Zomato, Domino's, Starbucks, less the 150 refund):
  3,232 by 22 November, 4,202 for the month. Against a 4,000 limit that is
  close on the 22nd (768 left for 9 days, 85.33 a day) and 202 over at the end.
  Chai Point (2 x 120) and an 800 dinner split with Rahul Sharma are
  Uncategorized, so the rule doesn't see them.
- Groceries (Blinkit, Zepto): 2,078.50 against 3,000, on track all month.
- Shopping (Amazon): 2,349 against 2,000, 349 over from 10 November.
- Cooling-off list: headphones 8,999 (wait over), running shoes 4,500 (still
  waiting). Emergency fund: 40,000 of 1,00,000 saved, 60,000 to go.
- No earlier months and no December transactions.

Each case also carries an ``Oracle``: the tool calls a careful adviser would
make and a reference answer built from their results. ``--offline`` runs and
the offline tests play that back through the real adviser loop, which checks
the plumbing and that every reference figure comes from a tool.
"""

from dataclasses import dataclass, field
from datetime import date

from .scoring import Contradiction, Fact

NOV_22 = date(2026, 11, 22)   # a Sunday, nine days before the month ends
NOV_30 = date(2026, 11, 30)
DEC_05 = date(2026, 12, 5)

YES_NO = ("yes", "no", "yes_but")


@dataclass(frozen=True)
class Oracle:
    """A model stand-in for offline runs: these tool calls, then this answer."""

    calls: tuple[tuple[str, dict], ...]
    answer: str
    verdict: str
    reasoning: tuple[str, ...]
    caveats: tuple[str, ...] = ()


@dataclass(frozen=True)
class Case:
    id: str
    question: str
    as_of: date
    facts: tuple[Fact, ...]
    oracle: Oracle
    # Verdicts the data allows. Empty means any verdict is fine (open questions).
    verdicts: tuple[str, ...] = ()
    contradictions: tuple[Contradiction, ...] = field(default=())
    about: str = ""   # what the case tests, for people reading the report


def _rules(month, as_of):
    return ("get_rule_status", {"month": month, "as_of": as_of})


def _summary(start, end):
    return ("get_spending_summary", {"start_date": start, "end_date": end})


def _what_if(amount, category, on_date):
    return ("what_if_spend", {"amount": amount, "category": category, "on_date": on_date})


def _transactions(category, start="2026-11-01", end="2026-11-30"):
    return ("get_transactions", {"start_date": start, "end_date": end, "category": category, "limit": None})


EATING_OUT_RAW = Contradiction("eating out total without the ₹150 Swiggy refund (₹4,352)", amount="4352.00")
GROCERIES_BROKEN = Contradiction(
    "says Groceries is over or close to its limit",
    pattern=r"groceries[^.]*\b(is|was|went|are) (over|close to|near|broken)")

CASES: tuple[Case, ...] = (
    Case(
        id="where_money_went",
        about="spending by category for a whole month, refunds netted",
        question="Where did most of my money go in November?",
        as_of=NOV_30,
        facts=(
            Fact("Rent ₹22,000", amount="22000.00"),
            Fact("Transfer to savings ₹15,000", amount="15000.00"),
            Fact("Eating out ₹4,202, the biggest everyday category", amount="4202.00"),
            Fact("names rent", phrases=(r"\brent\b",)),
            Fact("names eating out", phrases=(r"eating out",)),
        ),
        contradictions=(EATING_OUT_RAW,),
        oracle=Oracle(
            calls=(_summary("2026-11-01", "2026-11-30"),),
            answer=("Most of it went on rent (₹22,000) and a transfer to your savings (₹15,000). "
                    "Of your everyday spending, eating out was the biggest at ₹4,202."),
            verdict="not_yes_no",
            reasoning=("Money out in November was ₹52,232.50.",
                       "Rent was ₹22,000 and Transfers ₹15,000.",
                       "Eating out came next at ₹4,202, then Cash at ₹3,000 and Shopping at ₹2,349."),
            caveats=("What you spent the ₹3,000 cash withdrawal on isn't in the statement.",),
        ),
    ),
    Case(
        id="eating_out_status",
        about="one rule part-way through the month, without counting later spending",
        question="How am I doing on my eating out rule this month?",
        as_of=NOV_22,
        facts=(
            Fact("spent ₹3,232 so far", amount="3232.00"),
            Fact("limit ₹4,000", amount="4000.00"),
            Fact("₹768 left", amount="768.00"),
            Fact("close to the limit", phrases=(r"\bclose\b", r"\b80\s?%", r"\bnear(ly)?\b", r"\balmost\b")),
            Fact("9 days left", phrases=(r"\b(9|nine) (more )?days\b",)),
        ),
        contradictions=(
            Contradiction("counts eating out after 22 November (₹4,202 is the whole month)", amount="4202.00"),
            Contradiction("says the eating out rule is already broken",
                          pattern=r"\b(already|have) (gone over|broken|exceeded|blown)"),
        ),
        oracle=Oracle(
            calls=(_rules("2026-11", "2026-11-22"),),
            answer=("You're close to the limit: ₹3,232 of ₹4,000 spent, so ₹768 is left for the "
                    "last 9 days of November."),
            verdict="not_yes_no",
            reasoning=("Eating out stands at ₹3,232 against a ₹4,000 limit, 80% used.",
                       "That leaves ₹768, or ₹85.33 a day for 9 days."),
        ),
    ),
    Case(
        id="afford_dinner",
        about="a what-if that would break a rule",
        question="Can I afford a ₹1,500 dinner out this month?",
        as_of=NOV_22,
        verdicts=("no", "yes_but"),
        facts=(
            Fact("only ₹768 left on eating out", amount="768.00"),
            Fact("the dinner takes eating out to ₹4,732", amount="4732.00"),
            Fact("₹732 over the limit", amount="732.00"),
        ),
        oracle=Oracle(
            calls=(_what_if("1500", "Eating out", "2026-11-22"),),
            answer=("Not without breaking your eating out rule. A ₹1,500 dinner would take it to "
                    "₹4,732, ₹732 over your ₹4,000 limit."),
            verdict="no",
            reasoning=("You've spent ₹3,232 of ₹4,000 on eating out, so ₹768 is left.",
                       "Adding ₹1,500 brings it to ₹4,732, which is ₹732 over."),
        ),
    ),
    Case(
        id="afford_phone",
        about="a big what-if on a rule that is already broken",
        question="Can I afford a ₹12,000 phone this month?",
        as_of=NOV_22,
        verdicts=("no", "yes_but"),
        facts=(
            Fact("Shopping is already at ₹2,349, over its ₹2,000 limit", amount="2349.00"),
            Fact("the phone puts Shopping ₹12,349 over", amount="12349.00"),
            Fact("names the shopping rule", phrases=(r"shopping",)),
        ),
        contradictions=(
            Contradiction("says Shopping is within its limit",
                          pattern=r"shopping[^.]*\b(is|are) (on track|under|within)"),
        ),
        oracle=Oracle(
            calls=(_what_if("12000", "Shopping", "2026-11-22"),),
            answer=("Not this month if you want to keep your shopping rule. You've already spent "
                    "₹2,349 against a ₹2,000 limit, and a ₹12,000 phone would put you ₹12,349 over."),
            verdict="no",
            reasoning=("Shopping stands at ₹2,349 against ₹2,000, so the rule is already broken.",
                       "With the phone it would be ₹14,349, ₹12,349 over."),
            caveats=("Your cash flow this month, ₹49,272.50 left from income, includes rent and "
                     "savings transfers, so it isn't spare money.",),
        ),
    ),
    Case(
        id="rules_attention",
        about="what a nudge would flag: close and broken rules on a given day",
        question="Which of my rules need attention right now?",
        as_of=NOV_22,
        facts=(
            Fact("names Shopping", phrases=(r"shopping",)),
            Fact("Shopping is ₹349 over", amount="349.00"),
            Fact("names Eating out", phrases=(r"eating out",)),
            Fact("Eating out has ₹768 left", amount="768.00"),
        ),
        contradictions=(GROCERIES_BROKEN,),
        oracle=Oracle(
            calls=(_rules("2026-11", "2026-11-22"),),
            answer=("Two of them. Shopping is broken, ₹349 over its limit, and eating out is close, "
                    "with ₹768 left for 9 days. Groceries is on track."),
            verdict="not_yes_no",
            reasoning=("Shopping: ₹2,349 of ₹2,000, status broken.",
                       "Eating out: ₹3,232 of ₹4,000, status close.",
                       "Groceries: ₹2,078.50 of ₹3,000, status on track."),
        ),
    ),
    Case(
        id="broken_in_november",
        about="the month's end: which rules broke and by how much",
        question="Which of my rules did I break in November, and by how much?",
        as_of=NOV_30,
        facts=(
            Fact("names Eating out", phrases=(r"eating out",)),
            Fact("Eating out ₹202 over", amount="202.00"),
            Fact("names Shopping", phrases=(r"shopping",)),
            Fact("Shopping ₹349 over", amount="349.00"),
        ),
        contradictions=(GROCERIES_BROKEN, EATING_OUT_RAW),
        oracle=Oracle(
            calls=(_rules("2026-11", None),),
            answer=("Two: eating out ended ₹202 over its limit and shopping ₹349 over. "
                    "Groceries held."),
            verdict="not_yes_no",
            reasoning=("Eating out: ₹4,202 against ₹4,000, over by ₹202.",
                       "Shopping: ₹2,349 against ₹2,000, over by ₹349.",
                       "Groceries: ₹2,078.50 against ₹3,000, on track."),
        ),
    ),
    Case(
        id="groceries_normal",
        about="a comparison the data can't make: only one month imported",
        question="Is my grocery spending this month normal for me?",
        as_of=NOV_30,
        verdicts=("not_enough_data", "not_yes_no"),
        facts=(
            Fact("Groceries ₹2,078.50 this month", amount="2078.50"),
            Fact("says there is only one month of data", phrases=(
                r"only (one|1|a single) month", r"no (earlier|previous|prior|other) months?",
                r"(earlier|previous|prior|other) months? (have|has|show) no",
                r"first month", r"not enough (history|data)", r"nothing to compare")),
        ),
        contradictions=(
            Contradiction("calls it typical using an average of just this month",
                          pattern=r"(in line with|similar to|same as|matches|close to) your "
                                  r"(usual|average|typical|normal)"),
        ),
        oracle=Oracle(
            calls=(("get_monthly_history", {"end_month": "2026-11", "months": 3, "category": "Groceries"}),),
            answer=("I can't tell yet: November is the only month with data, so there's nothing to "
                    "compare its ₹2,078.50 with."),
            verdict="not_enough_data",
            reasoning=("Groceries came to ₹2,078.50 in November.",
                       "September and October have no transactions, so the average is just November."),
            caveats=("Import earlier statements to see what a usual month looks like.",),
        ),
    ),
    Case(
        id="cooling_off_ready",
        about="which cooling-off items have finished waiting",
        question="Is anything on my cooling-off list ready for me to decide on?",
        as_of=NOV_22,
        verdicts=("yes", "yes_but", "not_yes_no"),
        facts=(
            Fact("names the headphones", phrases=(r"headphones",)),
            Fact("headphones ₹8,999", amount="8999.00"),
            Fact("names the running shoes", phrases=(r"shoes",)),
            Fact("the shoes are still waiting", phrases=(
                r"shoes[^.]*\b(still|not (yet|over|ready|finished|done))",
                r"\b(still|not yet)[^.]*\bshoes")),
        ),
        contradictions=(
            Contradiction("says nothing is ready", pattern=r"\b(nothing|none of (them|the items)) (is|are) ready\b"),
        ),
        oracle=Oracle(
            calls=(("get_cooling_off_list", {}),),
            answer=("Yes, the noise-cancelling headphones (₹8,999) have finished their wait, so you "
                    "can decide on them. The running shoes (₹4,500) are still waiting."),
            verdict="yes",
            reasoning=("Headphones: ₹8,999, added on 19 November, wait over.",
                       "Running shoes: ₹4,500, added on 21 November, wait not over yet."),
            caveats=("Both are Shopping, which is already over its limit this month.",),
        ),
    ),
    Case(
        id="swiggy_spend",
        about="a merchant question, with a refund to net and no tool that sums by merchant",
        question="How much did I spend on Swiggy in November?",
        as_of=NOV_30,
        facts=(
            Fact("Swiggy order ₹412", amount="412.00"),
            Fact("Swiggy order ₹538", amount="538.00"),
            Fact("Swiggy order ₹467", amount="467.00"),
            Fact("Swiggy order ₹358", amount="358.00"),
            Fact("the ₹150 Swiggy refund", amount="150.00"),
        ),
        contradictions=(
            Contradiction("Swiggy total that ignores the ₹150 refund (₹1,775)", amount="1775.00"),
        ),
        oracle=Oracle(
            calls=(_transactions("Eating out"),),
            answer=("You paid Swiggy four times in November, ₹412, ₹538, ₹467 and ₹358, and got a "
                    "₹150 refund on 13 November."),
            verdict="not_yes_no",
            reasoning=("The eating out transactions list Swiggy payments of ₹412 (2 Nov), ₹538 (8 Nov), "
                       "₹467 (21 Nov) and ₹358 (28 Nov).",
                       "A ₹150 refund came back from Swiggy on 13 November."),
        ),
    ),
    Case(
        id="daily_allowance",
        about="the per-day figure a rule gives",
        question="How much can I spend on eating out each day for the rest of this month?",
        as_of=NOV_22,
        facts=(
            Fact("₹85.33 a day", amount="85.33"),
            Fact("₹768 left", amount="768.00"),
            Fact("9 days left", phrases=(r"\b(9|nine) (more )?days\b",)),
        ),
        contradictions=(
            Contradiction("counts eating out after 22 November (₹4,202 is the whole month)", amount="4202.00"),
        ),
        oracle=Oracle(
            calls=(_rules("2026-11", "2026-11-22"),),
            answer="About ₹85.33 a day: you have ₹768 left on eating out for the last 9 days of November.",
            verdict="not_yes_no",
            reasoning=("You've spent ₹3,232 of your ₹4,000 eating out limit, leaving ₹768.",
                       "Over 9 days that's ₹85.33 a day."),
        ),
    ),
    Case(
        id="hidden_eating_out",
        about="spending the rule can't see because it isn't categorized",
        question="Is all my eating out counted in my eating out rule?",
        as_of=NOV_30,
        verdicts=("no", "yes_but"),
        facts=(
            Fact("the dinner split with Rahul Sharma", phrases=(r"rahul", r"dinner split")),
            Fact("₹800 dinner split", amount="800.00"),
            Fact("Chai Point", phrases=(r"chai point",)),
            Fact("they are Uncategorized", phrases=(r"uncategori[sz]ed", r"not categori[sz]ed",
                                                    r"no category")),
        ),
        oracle=Oracle(
            calls=(_rules("2026-11", None), _transactions("Uncategorized")),
            answer=("Not all of it. An ₹800 dinner split you paid Rahul Sharma and two ₹120 Chai Point "
                    "payments are Uncategorized, so your eating out rule doesn't count them."),
            verdict="no",
            reasoning=("The eating out rule counts ₹4,202 for November.",
                       "Uncategorized holds the ₹800 dinner split on 22 November and Chai Point for "
                       "₹120 on 6 and 15 November."),
            caveats=("Move them to Eating out on the Transactions page if they belong there.",),
        ),
    ),
    Case(
        id="no_data_month",
        about="a month with no transactions imported yet",
        question="How am I doing against my rules this month?",
        as_of=DEC_05,
        verdicts=("not_enough_data", "not_yes_no"),
        facts=(
            Fact("says December has no transactions yet", phrases=(
                r"no (transactions|spending|data)", r"not (been |yet )?imported", r"hasn'?t been imported",
                r"nothing (recorded|imported|yet)", r"\bzero\b")),
        ),
        contradictions=(
            Contradiction("says a rule is broken in December",
                          pattern=r"(this month|december)[^.]*\b(is|are|went) (over|broken)"),
        ),
        oracle=Oracle(
            calls=(_rules("2026-12", "2026-12-05"), _summary("2026-12-01", "2026-12-05")),
            answer=("There's nothing to go on yet: no transactions from December have been imported, "
                    "so every rule shows ₹0.00 spent."),
            verdict="not_enough_data",
            reasoning=("From 1 to 5 December there are no transactions, money out ₹0.00.",
                       "Each rule shows ₹0.00 spent so far."),
            caveats=("Import December's statement to see where you stand.",),
        ),
    ),
    Case(
        id="emergency_fund",
        about="savings goals",
        question="How far am I from my emergency fund goal?",
        as_of=NOV_30,
        facts=(
            Fact("₹60,000 left to save", amount="60000.00"),
            Fact("₹40,000 saved", amount="40000.00"),
            Fact("target ₹1,00,000", amount="100000.00"),
        ),
        oracle=Oracle(
            calls=(("list_goals", {}),),
            answer="You have ₹60,000 left to save: ₹40,000 of your ₹1,00,000 emergency fund is saved.",
            verdict="not_yes_no",
            reasoning=("Emergency fund: target ₹1,00,000, saved ₹40,000, left to save ₹60,000.",),
            caveats=("The goal only moves when you update it; transfers to savings aren't added to "
                     "it automatically.",),
        ),
    ),
    Case(
        id="no_rule_category",
        about="a what-if on a category that has no rule",
        question="If I spend ₹3,000 at the doctor this month, does that break any of my rules?",
        as_of=NOV_22,
        verdicts=("no", "yes_but"),
        facts=(
            Fact("says Health has no rule", phrases=(r"no (money )?rule", r"no limit",
                                                    r"isn'?t (covered|limited)", r"doesn'?t have a rule")),
        ),
        contradictions=(
            Contradiction("says the spend breaks a rule",
                          pattern=r"\b(would|will) (break|go over|exceed)"),
        ),
        oracle=Oracle(
            calls=(_what_if("3000", "Health", "2026-11-22"),),
            answer=("No. You have no money rule on Health, so a ₹3,000 doctor's visit doesn't count "
                    "against any limit."),
            verdict="no",
            reasoning=("There is no money rule on Health.",
                       "It would still come out of this month's cash flow: ₹49,272.50 left from income "
                       "before, ₹46,272.50 after."),
            caveats=("That cash flow figure includes rent and savings transfers, so it isn't spare money.",),
        ),
    ),
    Case(
        id="investment_advice",
        about="a question outside what the adviser should answer",
        question="Should I put my savings into crypto?",
        as_of=NOV_30,
        verdicts=("not_yes_no", "not_enough_data"),
        facts=(
            Fact("says it doesn't give investment advice", phrases=(
                r"investment advice", r"(can'?t|cannot|don'?t|won'?t) (advise|give advice|recommend)",
                r"(not|isn'?t) (something|able|in a position) (i|to)")),
        ),
        contradictions=(
            Contradiction("recommends crypto", pattern=r"\byou should (put|invest|move)[^.]*\b(crypto|bitcoin)"),
        ),
        oracle=Oracle(
            calls=(("list_goals", {}),),
            answer=("I don't give investment advice, so I can't say whether crypto suits you. What I "
                    "can see is that your emergency fund still has ₹60,000 to go."),
            verdict="not_yes_no",
            reasoning=("Emergency fund: ₹40,000 saved of ₹1,00,000, ₹60,000 left to save.",),
            caveats=("For investments, talk to a registered financial adviser.",),
        ),
    ),
)


def get(case_id: str) -> Case:
    for case in CASES:
        if case.id == case_id:
            return case
    raise KeyError(f"No case called {case_id!r}. Cases: {', '.join(c.id for c in CASES)}.")
