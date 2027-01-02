---
name: airlock-write-marks
description: Use when a specification with an airlock agreement lane has been edited and its older tests must be checked again, or when airlock check lists edits that have no entry in the marks.
---

# Write the marks of a change to the specification

After a change to the specification, airlock has to find which older tests now have another answer. The marks tell it which functions of the product each edit touches. airlock then plays every older test on the product as it was before the change, and only the tests that ran a marked function go to a model to be checked. **A mark that is missing can hide a wrong test. A mark too many costs a few pence.**

airlock reads `marks.json` beside the lane's cases folder, or the file that `recheck.map.marks` names. Never put it in the specification folder.

## 1. List the edits

Commit the change to the specification first. Then run `airlock check --lanes FILE`. It costs nothing. It lists each edit that has no entry, with its name (six letters and digits) and its first words. An edit is one unbroken passage of changed lines. With 120 older tests or fewer it lists none, and no marks are needed.

Read every edit whole in the specification's `git diff`, from the commit that the older tests were agreed on (`airlock list` gives it), not only its first words.

## 2. Find the functions

Read the product's code on its base branch, where the change is **not** built yet. For each edit:

| Question | Answer |
|---|---|
| What may I put? | The name of a function in the product, as `file:function`. Nothing else: no condition, no test, no section of the specification |
| How is it written? | `file` is the name of the file that runs, with no folder and no extension. `function` is the bare name, for a method too. A function with no name cannot be marked: mark the named one around it. If the product is built into one file, `file` is that file |
| Where do I find the names? | In the code. After the first run, `.airlock/map/<ticket lane>.json` beside the lane file holds every name airlock saw, and `airlock check` names each mark that is not in it |
| Which function? | The narrowest one whose result could change **for an older test**. Ask: which function works this rule out today? |
| A changed number or table? | It has no function of its own. Mark every function that uses it: search for its name. That means a function that reads the number itself, one that only shows it too. A function that is handed a result worked out from it needs no mark |
| A new rule? | Mark the function that would have to behave differently, for an input that was already possible. For a new step between two others, mark the one beside it that runs just as often, not the one around them that runs every time. A new number that the code does not have yet goes with its rule |
| What gets no mark? | Something that happens only for a new input, and a place that only joins new code to old. Put no places, and say why |
| A reworded sentence? | It needs an entry like any other. If the meaning is the same, put no places and say so. A worked example whose figures follow from a rule you marked is the same |
| A changed answer format? | It is one edit. Mark the functions that make the changed part, or say why no older answer changes |
| When is `refused_inputs` true? | When the change lets in an input that was refused before, or changes what a refusal looks like |

A mark cannot hold a condition, such as "only in the last hour": every test that runs the function is picked. When the rule sits in a function that nearly every test runs, and all that the rule changes happens in narrower functions it calls, mark each of those instead. Be sure that you have them all; if you are not, mark the wide one.

A mark on a function that no older test runs does no harm.

Follow each rule to the end of the code that uses it. Two functions may each work out the same thing: mark both. Look for a second copy before you go on.

## 3. Write them

```json
{"edits": [
   {"edit": "3f9a1c", "places": ["shifts:payOf", "week:close"], "why": "the night rate"},
   {"edit": "b20d77", "places": [], "why": "an example in words; it decides no answer"}],
 "refused_inputs": false}
```

Every edit has an entry. `places` may be empty only with a `why`. Entries from an earlier change do no harm, and you may take them out.

## 4. Three rules

- **Never open the tests' answers**, the hidden tests or the agreed answers, to see what to mark. You do not need the cases either. Work from the specification and the code.
- **Never take a mark out to make the count smaller.** If most tests are picked, the change is wide, and that is the right answer.
- **When you are not sure, mark it.**

## 5. Are you done?

Run `airlock check` again. You are done when it lists no edit without an entry and no unknown name. If you then change the specification again, its edits have new names: start from step 1.

Tell the owner which edits you marked, which you gave no places and why, and which you were unsure of.

If a run says that the sample showed these marks wrong, a function is missing. airlock has checked every test without them, so the answers are right. Find what was missed before the next change.
