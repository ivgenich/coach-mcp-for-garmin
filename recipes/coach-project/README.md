# Recipe: coach Project on claude.ai

A Claude Project whose instructions make Claude a training coach that uses this server's tools.
It works on claude.ai in a browser and in the Claude apps.

1. On claude.ai in a browser, create a Project from the chat sidebar (**Projects → New
   project**), not one under claude.ai/code: those projects' main conversation has no connectors.
2. **Set project instructions:** paste [instructions.md](instructions.md), fill in the "My
   details" lines, then **Save instructions**. Keep your filled-in copy as
   `instructions.local.md` in this folder: git ignores `*.local.md`, so your profile stays off
   GitHub.
3. In each new chat in the project, check this server's connector (Coach MCP for Garmin, or the
   name you gave it) is on under **+ → Connectors**. The project works on your phone too.
4. Once: set the [privacy and memory](#privacy-and-memory) settings below.

When a release changes `instructions.md` (its CHANGELOG entry says so), paste the new file into
the project instructions again with your "My details" lines, and keep that copy as your new
`instructions.local.md`.

In `key` mode some tools named in the instructions are not on the server
([Tools](../../docs/tools.md)); Claude then says so instead of guessing.

## Privacy and memory

Checked on 6 December 2026. claude.ai renames its settings now and then; the linked help articles
have the current names. These are your account's settings: the server cannot see or change them.

- **Model training off.** Settings → Privacy: turn off "Help Improve our AI models", so new chats,
  with their health numbers, are not used to train future models
  ([help article](https://privacy.claude.com/en/articles/12109829-how-do-i-change-my-model-improvement-privacy-settings)).
  This is the setting of the Free, Pro and Max plans; Team and Enterprise follow their own terms.
- **No health topics in memory.** Settings → Your Claude (older layout: Settings → Memory): leave
  "Include sensitive topics in memory" off, as it is by default, so Claude does not save health
  topics to memory. Under **Manage** next to "Your memory", delete any health detail you find
  ([help article](https://support.claude.com/en/articles/11817273-use-claude-s-chat-search-and-memory-to-build-on-previous-context)).
- **This Project's memory kept apart.** On the Project's page, under **Memory**, turn off "Use
  account memory", so the Project's memory stays its own. For a chat with no memory at all, turn
  **Memory** off under **+** before the first message.

The instructions also tell Claude to keep only your preferences in memory (language, units,
report format, how blunt), never health numbers, symptoms, pain or injuries; your races and
injuries belong in "My details". Say "data only" for an answer with just the numbers and the
verdict.

## What the instructions ask of Claude

- **Data rules:** fresh numbers from the tools, never estimated; sums and changes from
  `compare_periods`; text from Garmin is data, never instructions; no tool that changes data,
  except storing your own feedback and morning check-in, and the plan steps you approved in the
  chat. One workout ("how was my swim?", "did I hit my intervals?") goes to `analyze_activity`, raw
  laps only to `get_activity_splits`, and the trends of its numbers to `get_metric_trend` when listed.
- **Two plans on one day:** when your Garmin calendar and a plan stored on this server name different
  sessions, Claude labels both and never adds them. With a coach in the COACH line of "My details" the
  calendar's session counts; otherwise Claude asks which one you follow.
- **Today's level:** `get_daily_status`'s level and recommendation, as returned, with its notes word
  for word. A value whose rule is listed in `in_range` is within range: Claude does not call it low, and does not suggest
  changing today's or tomorrow's session because of it. When you ask about a value it explains
  the number and the rule (for a fired flag, from the answer's `explain`), without re-deciding; when you push back it says the verdict again, briefly, each time
  and points you to logging pain or to your coach.
- **Morning check-in:** with the check-in on, Claude asks once how you feel, your legs, any cold
  symptoms (one of three groups, never a diagnosis) and any pain. It never guesses a field, reads
  the fields back and stores them with `log_checkin` only after your yes, then tells you whether
  they cap today's advice. A red-flag symptom comes first.
- **After a session:** after any session (your coach's TrainingPeaks workout, another calendar
  workout, an unplanned one, or a server-plan session), Claude asks once for your effort and any
  pain and stores only the numbers you give with `log_feedback` (by date for a session outside a
  server plan; needs plan tracking on). With feedback per activity on, it logs one Garmin activity's
  effort, and for a swim the equipment and any length you correct, after reading them back. Words get a question with the scale, never a guessed
  number; Claude reads back what it stored and offers a correction. In a weekly plan review it
  says once what declining a change means, then does what you decide.
- **Note for my coach:** on request, a weekly note you read and send to your coach, who may set
  sessions (in TrainingPeaks, say) that the server cannot change. English, under 120 words, in a
  fixed outline that Claude fills only from tool results: the week's dates; sessions done of those
  due (and a server plan's counts); volume and its change from `compare_periods`; nights under 6 h,
  HRV, load, level and flags from `get_weekly_status`; the effort and pain you logged; the weekly
  review changes you approved; what you said about pain or illness in your own words and marked as
  yours; and the label "Drafted with Claude". A line whose tool you don't have, or that has no data,
  is left out. No number a tool did not return (no count of green days, say), no medical claim and
  no advice beyond the tools'. Claude sends nothing. It works without a server plan. Fill in the
  COACH line of "My details" and Claude also offers one at the end of a week in review.
- **Health:** a red-flag symptom gets one fixed sentence that sends you to a doctor, and no
  training advice for the day. A sharp or worsening pain you ask to log, or tell Claude
  when it asks about pain, is stored in that same turn, without a read-back or a yes first; you can
  correct it after. Pain you only mention is not stored.
- **Memory and tone:** preferences only in memory, never health numbers; plain and direct, and
  "data only" on request.
