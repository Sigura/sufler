"""A scripted five minute call for load measurements: a desk of notes, an indexed store, three
topics and a question to you in each, one phrase every five seconds."""

from __future__ import annotations

from typing import Any

from conftest import Script, say

from sufler.meeting import Meeting

TOPICS = [
    (
        "Release",
        [
            "Let us start with the release on Friday.",
            "The build is green since this morning.",
            "We ship the mobile app first, then the web.",
            "QA found two small issues in the release candidate.",
            "Both are fixed and merged.",
            "Artur, is the rollback plan ready for the release?",
            "We keep the previous build for a fast revert.",
            "The database migration goes forward only.",
            "So a revert of the app is safe, the schema stays.",
            "Marketing wants the release notes by Thursday.",
            "I will write them tomorrow.",
            "Any other risk for the release?",
            "The payment provider changes its API next week.",
            "That is after the release, so fine.",
            "Then the release is on track.",
            "Let us keep an eye on the crash rate after we ship.",
            "The dashboard has an alert for that.",
            "Good, the release part is done.",
            "Next we talk about money.",
            "Wait, one more thing on the release.",
        ],
    ),
    (
        "Budget",
        [
            "The budget for next quarter is due on Monday.",
            "Servers cost more than planned this month.",
            "The money went to the new database replicas.",
            "Can we move some budget from travel?",
            "Travel is already small, maybe from tools.",
            "Artur, how much money do we need for the servers?",
            "About twenty percent more than this quarter.",
            "Finance will ask why the budget grows.",
            "The replicas cut the downtime, that is the reason.",
            "We should show the incident numbers next to the cost.",
            "I have the numbers from the last postmortem.",
            "Put them in the budget sheet then.",
            "The sheet is shared with finance already.",
            "Who signs off the budget this time?",
            "The CTO, on Wednesday.",
            "Then we send it Tuesday evening.",
            "The money for conferences stays as it is.",
            "Fine, the budget part is clear.",
            "Let us move to hiring.",
            "One last word on the budget: no new tools.",
        ],
    ),
    (
        "Hiring",
        [
            "We have two open positions in the backend team.",
            "Five candidates passed the first round.",
            "The second round is a system design interview.",
            "We need two interviewers each day next week.",
            "I can take Tuesday and Thursday.",
            "Artur, can you take the Monday interviews?",
            "The take home task is too long, candidates say.",
            "We could cut it to two hours.",
            "Then we lose the part on testing.",
            "We can ask about testing in the interview instead.",
            "Good idea, I will change the task.",
            "The offer for the first candidate went out today.",
            "She asked for a later start date.",
            "That is fine, March works.",
            "The recruiter wants feedback within a day.",
            "We are slow with feedback, that is true.",
            "Let us write it right after each interview.",
            "OK, hiring is settled.",
            "Anything else for today?",
            "No, thanks everyone.",
        ],
    ),
]


def keeper(script: Script) -> None:
    """The outline keeper opens a section at each topic and marks the question to you."""

    def reply(material: dict[str, Any]) -> dict[str, Any]:
        new = [p for p in material["phrases"] if p.get("new")]
        texts = {p["id"]: p["text"] for p in new}
        found: dict[str, Any] = {"op": "append"}
        for title, said in TOPICS:
            opened = [i for i, text in texts.items() if text == said[0]]
            if opened:
                found = {"op": "new", "title": title, "from": opened[0]}
        asked = [i for i, text in texts.items() if text.startswith("Artur,")]
        if asked:
            found["marks"] = [{"phrase": asked[0], "mark": "question_to_me"}]
            found["tiles"] = [{"phrase": asked[0], "title": texts[asked[0]][7:40], "keys": []}]
        return found

    script.keeper = [reply] * 200


async def run(meeting: Meeting) -> None:
    second = 0.0
    for _, said in TOPICS:
        for text in said:
            await say(meeting, second, text)
            second += 5
    await meeting.finish()
