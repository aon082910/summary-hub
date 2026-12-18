"""Prompt text. Kept in one place so it is easy to tune."""

WATCH = """You are watching a short video. Use BOTH the pictures and the sound.
Return ONLY a JSON object with these keys:
- "transcript": the spoken words, word for word ("" if nobody speaks; do not write out song lyrics)
- "on_screen_text": list of text shown on screen (captions, labels, slides)
- "visual_steps": list of what is shown or done, in order (actions, tools, ingredients with amounts, results);
  start an item with its time as [MM:SS] only when you can tell the time well
- "key_points": list of the main ideas or tips
- "is_howto": true if the video teaches how to do something
- "language": language code of the speech, e.g. "en"
Do not guess facts that are not in the video. Item tag: {nonce}"""

WRITE = """You turn a video analysis into a clear study note.
Video metadata:
{meta}

Analysis (transcript or section summaries, on-screen text, still frames and what is shown):
{analysis}

Return ONLY a JSON object with these keys:
- "title": short, specific title (max 80 characters, no emojis, no clickbait)
- "tldr": one or two sentences
- "topic": exactly one of: {topics}
- "subtopic": one or two words, Title Case (e.g. "Drywall", "Pasta").
  Reuse one of these existing folders when it fits: {existing}
- "tags": 3-8 lowercase tags
- "key_points": list of the main points, each one sentence
- "steps": numbered how-to steps if the video teaches a method, else []
- "on_screen": important on-screen text or visuals worth remembering, else []
- "quotes": at most 2 short quotes (under 15 words each), else []
- "chapters": only if the analysis has "sections": list of {{"time": "HH:MM:SS-HH:MM:SS", "title": "...", "summary": "1-2 sentences"}}, else []
- "skill_candidate": true only if this teaches a repeatable method someone could follow as a checklist
- "note_type": "recipe" if it shows how to cook or prepare food or a drink, "howto" if it shows how to repair,
  build, fix or make something, else "other"
- "ingredients": recipes only: every ingredient with its amount as said or shown ("2 cups flour"; keep the amount
  out only if none is given), else []
- "tools_materials": how-tos only: tools and materials needed, with sizes or quantities when shown, else []
- "checklist": how-tos only: short check items in doing order, for someone doing the job ("Turn off the power"), else []
{timing}Only use facts from the analysis. Item tag: {nonce}"""

# added to WRITE when the analysis carries time markers like [01:05] or section times
TIMING_RULES = """Time markers: the analysis has times. Start each step, and each key point that matches a moment in the
video, with its time in square brackets, like "[01:05] Cut the board" or "[1:02:10] ...". Use only times that appear in
the analysis (a [MM:SS] marker or a section time); never invent or guess a time. Leave the bracket out when unsure.
"""

# Used when the video already has captions: Gemini skips the slow word-for-word transcript.
WATCH_VISUAL = """You are watching a short video. Its spoken words are already known (below).
Look at the pictures and listen for anything the captions miss.
Return ONLY a JSON object with these keys:
- "on_screen_text": list of text shown on screen (captions, labels, slides)
- "visual_steps": list of what is shown or done, in order (actions, tools, ingredients with amounts, results);
  start an item with its time as [MM:SS] only when you can tell the time well
- "key_points": list of the main ideas or tips
- "is_howto": true if the video teaches how to do something
Do not guess facts that are not in the video. Item tag: {nonce}

Known captions:
{captions}"""

FRAMES = """These are still frames from a video, in time order. Their times are: {times}.
For each frame, write down what someone taking notes would need: slide or on-screen text,
code, numbers, diagram contents, or the action shown. Skip frames that show only a person talking.
Return ONLY a JSON object: {{"frames": [{{"time": "HH:MM:SS", "text": "..."}}]}}
Item tag: {nonce}"""

SECTION = """Summarize this part ({span}) of a longer {what} as study notes.
Return ONLY a JSON object with:
- "summary": 2-4 sentences
- "points": list of key points, facts, numbers and steps (keep exact names, commands and values)
Part:
{text}
Item tag: {nonce}"""

CHAPTER = """You turn one book chapter into a clear study note.
Book: {book}
Author: {author}
Chapter: {chapter}

Chapter text (or summaries of its parts):
{analysis}

Return ONLY a JSON object with these keys:
- "title": short, specific title for this chapter's note (max 80 characters; may keep the chapter name)
- "tldr": one or two sentences
- "topic": exactly one of: {topics}
- "subtopic": one or two words, Title Case
- "tags": 3-8 lowercase tags
- "key_points": list of the main ideas, arguments and facts, each one sentence
- "steps": numbered how-to steps if the chapter teaches a method, else []
- "on_screen": important lists, tables, formulas, definitions or examples worth keeping, else []
- "quotes": at most 2 short quotes (under 15 words each), else []
- "chapters": []
- "skill_candidate": true only if this chapter teaches a repeatable method someone could follow as a checklist
Only use facts from the chapter. Do not copy long passages. Item tag: {nonce}"""

COURSE = """You are writing the summary page for a {kind}, from its {unit} notes.
{Kind}: {course}
{Unit} notes (in order):
{lessons}

Return ONLY a JSON object with:
- "title": the {kind} name, cleaned up
- "overview": 3-5 sentences: what the {kind} teaches or argues, and who it is for
- "topic": exactly one of: {topics}
- "tags": 3-10 lowercase tags
- "outcomes": list of what a reader or learner can do or understand after the {kind}
- "module_summaries": list of {{"module": "...", "summary": "1-2 sentences"}} for its modules or parts, in order
  ([] for a {kind} without modules or parts)
- "key_concepts": list of {{"term": "...", "meaning": "one sentence"}}
- "skill_worthy": true if the {kind} teaches a repeatable method that could become a step-by-step skill
Only use facts from the {unit} notes. Item tag: {nonce}"""

SKILL = """Write a Claude Code skill (a SKILL.md file) from these source notes.
The skill must teach Claude to DO the method the sources teach, as clear numbered steps.
Source name: {source}
Source notes:
{notes}

Rules:
- Use only facts and steps found in the source notes. Do not add outside knowledge.
- "name": lowercase-hyphen slug, max 50 characters.
- "description": one or two sentences, max 400 characters: what it does AND when to use it ("Use when ...").
- "steps": numbered, imperative, specific; each ends with a source reference like [ref: <lesson or note title>].
- "gotchas": warnings and common mistakes from the sources.
- "when_not": cases where this skill does not apply (only if the sources say so), else [].
Return ONLY a JSON object with keys: "name", "description", "title", "overview", "steps", "gotchas", "when_not".
Item tag: {nonce}"""

VERIFY = """Check each numbered step of a draft skill against its source notes.
The list holds steps, warnings and "when not to use" cases. For each numbered line, answer whether
the source notes support it. A line that adds facts, risks or cases the notes do not mention is NOT supported.
Steps:
{steps}

Source notes:
{notes}

Return ONLY a JSON object: {{"checks": [{{"step": 1, "supported": true, "why": "short reason"}}]}}
Item tag: {nonce}"""

UPGRADE = """Below is a finished study note. Add what is missing, using ONLY facts already in the note
(and the timed captions, if given). Do not invent amounts, tools or times.
Return ONLY a JSON object with these keys:
- "note_type": "recipe" (cooking or drinks), "howto" (repair, build, fix, make) or "other"
- "ingredients": recipes only: ingredients with amounts as the note gives them, else []
- "tools_materials": how-tos only: tools and materials, else []
- "checklist": how-tos only: short check items in doing order, else []
- "steps": {steps_rule}
Note:
{note}
{captions}Item tag: {nonce}"""

UPGRADE_STEPS_PLAIN = 'always [] (leave the steps as they are)'
UPGRADE_STEPS_TIMED = ('the numbered steps of the note rewritten with a time in square brackets at the start of each step '
                       'that matches a moment in the timed captions, like "[01:05] Cut the board"; never invent a time; '
                       'keep the steps otherwise the same; [] if the note has no steps')

MERGE = """These {n} notes cover the same or nearly the same video topic. Write ONE best-version note that keeps
everything useful from all of them, without repeating, and says where they differ.
{notes}

Return ONLY a JSON object with these keys:
- "title": short, specific title (max 80 characters, no emojis)
- "tldr": one or two sentences
- "topic": exactly one of: {topics}
- "subtopic": one or two words, Title Case
- "tags": 3-8 lowercase tags
- "key_points": the main points, each one sentence, no duplicates
- "steps": the best numbered how-to steps (combine the notes' steps; keep step order), else []
- "on_screen": important on-screen text or visuals worth keeping, else []
- "quotes": at most 2 short quotes (under 15 words each), else []
- "chapters": []
- "note_type": "recipe", "howto" or "other"
- "ingredients": recipes only, with amounts (the fullest list among the notes), else []
- "tools_materials": how-tos only, else []
- "checklist": how-tos only, short check items in doing order, else []
- "differences": list of short sentences on how the notes differ (amounts, methods, tips only one has), else []
- "skill_candidate": true only if this teaches a repeatable method
Only use facts from the notes. Item tag: {nonce}"""

FLASHCARDS = """Make study flashcards from this note ("{title}").
Return ONLY a JSON object: {{"cards": [{{"q": "...", "a": "..."}}]}}
Rules:
- {n} cards at most; fewer if the note holds little. Skip filler.
- One fact per card. The question must make sense alone (name the subject, no "this video").
- The answer is short (one or two sentences), copied in meaning from the note. Never add outside facts.
- Prefer definitions, steps in order, numbers, amounts, cause and effect, and common mistakes.
Note:
{note}
Item tag: {nonce}"""

IDEAS = """You read a study note and suggest practical business ideas for AllorNothingHQ: a small online business
run by one person that sells products (Etsy, Shopify, Gumroad, 3D prints, digital files) and builds small apps.
Only suggest an idea the note really supports (a tactic, product, price, listing or marketing step to try).
Return ONLY a JSON object: {{"ideas": [{{"idea": "one clear sentence, starting with a verb", "why": "short reason from the note"}}]}}
Give 0 to 3 ideas; return {{"ideas": []}} when the note holds nothing usable. Do not repeat ideas already listed.
Ideas already listed:
{existing}

Note ("{title}"):
{note}
Item tag: {nonce}"""
