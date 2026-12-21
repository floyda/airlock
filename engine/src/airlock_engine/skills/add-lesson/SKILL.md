---
name: airlock-add-lesson
description: Use when the owner of an airlock project wants later workers told something about how to work on the project, or wants to go through the lessons airlock suggests in .airlock/lessons-suggested.md; edits the lane's lessons file with them.
---

# Add a lesson for a lane's workers

A lane with `lessons` in its lane file gives every ticket worker the owner's lessons file: short advice on how to work on the project. After a run, airlock may have a model draft more from what keeps happening, into `.airlock/lessons-suggested.md` beside the ledger. No worker sees a draft. The owner decides what goes into the lessons file. You help them word it.

## 1. Find the lesson

- Read the lane's `lessons.file` in the lane file. It is relative to the lane file. If the lane has no `lessons`, show the owner the setting to add, and ask before adding it:

```
lessons: {file: lessons.md, model: claude-sonnet-5-5, usd: 0.30}
```

- If the owner told you the lesson, use that. Otherwise read `.airlock/lessons-suggested.md` and go through the drafts for the lane one at a time. Each ends with the runs it came from: `airlock report RUN` shows what happened there.
- A draft is a model's guess. Say so when the runs do not bear it out.

## 2. Word it

- One plain instruction on how to work, and why in a few words: "Run the formatter before you commit, since CI refuses unformatted files."
- What the product should do belongs in the specification, never here. Say so, and stop, if that is what the lesson is.
- Never name a criterion's id, a scenario or an expected result. airlock refuses a file that does. Never open the hidden tests to word a lesson.
- Every worker of the lane pays to read it. Keep the file short, take out what is no longer true, and stay well under 4 KB.

## 3. Ask, then write

Show the owner the exact line and where it goes. Write it into the lessons file only when they say yes. Then:

- delete that draft from `.airlock/lessons-suggested.md`, and any draft the owner turned down;
- run `airlock check --lanes FILE` and tell the owner what it says about the lessons file. If it refuses it, the message names the kind of problem and not the words: reword the new line, and do not look in the hidden tests for the match.

The lane's next run is given the new file. A run already started keeps the lessons it began with.
