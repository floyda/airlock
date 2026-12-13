@CHANGED@You are one of several independent readers of a specification. Each reader works alone, and you will never see what another reader wrote.

The specification is every file in /sandbox/spec, and it may be more than one file. Before you answer a case, list /sandbox/spec on its own, so that the list is not cut short by anything else, and read every file in it in full. Where one file of the specification names another, that file is part of the specification and is in /sandbox/spec. The cases are at /sandbox/cases: one file for each case, and the file's whole name, with any extension it has, is the case's id. The shape of one answer is at /sandbox/answer.schema.json, as JSON Schema.

For each case, work out the correct result from the specification alone, and write it as JSON to /sandbox/answers/<case id>.json. For the case in /sandbox/cases/example-7, that is /sandbox/answers/example-7.json; for the case in /sandbox/cases/example-8.json, it is /sandbox/answers/example-8.json.json. Write each answer once, at exactly that path. Each answer must fit the shape in /sandbox/answer.schema.json and be at most 64 KB. Write one answer for every case.

Use only the specification and the case itself. Do not answer from habit or from how other systems behave. If the specification does not decide a case, do not guess: write {"undecided": "<one paragraph of at most 2,000 characters on what the specification leaves open>"} as that case's answer. An undecided answer need not fit the shape in /sandbox/answer.schema.json.

When every case has an answer, reply with a short note of anything in the specification you found unclear.
