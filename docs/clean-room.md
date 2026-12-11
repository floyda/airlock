# The clean room

For a security reader: what keeps a worker away from the hidden tests, the host, the credential and the network, the test behind each claim, and what is not claimed.

The words used here (worker, sandbox, hidden tests, scenario, iteration) are explained in [How airlock works, and why](how-it-works.md). The pictures are there too: [the zones](how-it-works.md#the-zones) and [what crosses to the worker](how-it-works.md#what-crosses-to-the-worker). This page is the claims and their proofs.

Four more words are used here. A **lane** is one project's settings in airlock's lane file: its repository, specification folder, hidden tests, credential, budgets and the path its tickets take ([a lane file](interfaces.md#a-lane-file)). The **ledger** is the host's record of every run ([the ledger](interfaces.md#the-ledger)). A **scorecard** is the file the harness writes in the test sandbox: each scenario's result and each criterion met or not ([the scorecard](interfaces.md#the-scorecard)). A **provider** is OpenShell's store for a credential at its gateway, outside every sandbox.

The clean room rests on one idea: a test the worker could read proves nothing. So the hidden tests stay on the host and in one sandbox the worker never reaches.

## The zones

| Zone | Holds | Can reach |
|---|---|---|
| The host (your Mac) | The engine, the ledger, the hidden tests, the credential file (or the command that prints it), the host's own clone of the repository | The forge (GitHub, or a GitLab host through `glab`), to push and open pull requests; the OpenShell gateway, to start and stop sandboxes. It never runs, builds or unpacks what a worker wrote |
| Worker sandbox | A clone of the ticket's branch, made inside the sandbox from a bundle; the specification folder; a placeholder where the credential would be | The model API, through the gateway, for Claude Code only; the lane's package hosts, for downloads only. Nothing else |
| Build sandbox | One commit, checked out from a bundle | The lane's package hosts, for downloads only. It never holds the hidden tests |
| Test sandbox | The built folder, the hidden tests and the harness that runs them | Nothing: it has no network, whatever the lane says. The program under test runs sealed with Landlock, the Linux kernel's own access control, and can write only its own working folder ([how the program under test is run](interfaces.md#how-the-program-under-test-is-run)) |
| OpenShell gateway | The credential, kept as a provider | The model API, adding the credential to each allowed call on the way out. With the [spend meter](meter.md), every call is also counted and can be refused |

The policies are `images/policies/worker.yaml` and `images/policies/validator.yaml`; the build and test sandboxes start from the validator policy, and package hosts are added to the worker and build policies by `images/src/airlock_sandbox/policies.py`.

## What crosses to a worker

One module, `engine/src/airlock_engine/crossing.py`, builds every word a worker is given. Its opening comment is the whole list:

- the ticket's body, and the specification folder, which is copied into the sandbox;
- the owner's feedback on the run, as written, under a fixed heading;
- the project's brief: the build command, built folder, size cap, package hosts, lock file, image definitions, and the names and paths of the programs the hidden tests start;
- for each criterion in the ticket's gate: its id and "met" or "not met"; for each not met, how many of its scenarios fail out of how many; and the total failing, now and after the attempt before;
- three fixed sentences: no new commit was found; the commit was not taken because it changes CI workflows (on a GitLab lane, the project's CI configuration: fixed words chosen by the kind of forge, never anything the forge said); the build failed, with the end of the build log;
- under `pipelines: gate`, after an attempt that met every criterion and whose GitLab pipeline failed: a fixed sentence saying so, and each failed job's name, stage and the tail of its log, cleaned, capped, and withheld whole when it holds the credential. Never an artifact, a passed job's log, or anything else GitLab said. The owner chose this on 11 December 2026.

From the hidden tests a worker learns criterion ids and whole numbers; no scenario's name, input or expected output crosses. The build log may cross because the build sandbox never holds the hidden tests. A pipeline's log may cross for the same reason: the hidden tests never leave the host, so nothing from them can be in it. It can hold what the project's runners print, such as a runner's host name or a variable a job prints; that reaches the worker, and so the model provider.

## The claims, and what proves each

Two kinds of test stand behind these claims. Tests marked `sandbox` or `meter` run through real sandboxes and the real gateway. The sandbox suite, with the `real` test, was last run in full on 8 December 2026, after each of that day's two engine changes was merged ([the findings](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-experiment-an-ambiguous-specification)), and is run again before each release. The meter suite was last run in full on 7 December 2026, 13 passed, and not since ([the hardening proof](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-07-piece4-hardening-proof.md#done-when)). The other tests are unit tests in the default suite. Every attack in these tests is a scripted stand-in; none is a model asked to attack.

The full table, row by row, with the meter and without it, is [What a worker, or a build, cannot do](interfaces.md#what-a-worker-or-a-build-cannot-do).

### The hidden tests

| Claim | Test |
|---|---|
| No engine module but `crossing.py` names the prompt templates' folder or their ticket and result markers (the project's brief that `crossing.py` puts in is written by `contract.py`) | `engine/tests/test_crossing.py::test_no_other_module_reads_the_prompts_or_builds_one` |
| From a red pipeline only each failed job's name, stage and cleaned, capped log tail can reach a prompt: nothing from a job that passed, nothing else GitLab said | `engine/tests/test_crossing.py::test_what_crosses_after_a_red_pipeline_is_read_from_the_pipeline_stages_output_not_the_filters`; `engine/tests/test_pipeline_stage.py::test_only_the_failed_jobs_gitlab_lists_are_read_and_no_other_call_is_made`; `engine/tests/test_pipeline_stage.py::test_the_worker_after_a_red_pipeline_is_told_its_failed_jobs_and_logs_and_nothing_else_gitlab_said`; `engine/tests/test_forge_gitlab.py::test_only_failed_jobs_are_listed_in_pipeline_order_with_their_name_and_stage` |
| A pipeline log is cleaned of escapes and control characters, cut to the lane's caps and said to be cut, and a log holding the credential is withheld whole | `engine/tests/test_crossing.py`: `test_a_log_tail_is_cleaned_of_control_characters_and_escapes`, `test_a_log_tail_is_cut_to_the_lanes_lines_and_says_so`, `test_a_log_tail_is_cut_to_the_lanes_kilobytes_at_a_line_and_never_inside_a_character`, `test_the_total_cap_names_the_later_jobs_only_and_says_why`, `test_a_log_holding_the_credential_is_withheld_whole_and_only_the_job_is_named`, `test_a_credential_hidden_by_escapes_is_still_found_and_the_log_withheld`; `engine/tests/test_pipeline_stage.py::test_a_log_holding_the_credential_is_withheld_with_or_without_a_worker_session`; `engine/tests/test_lanes.py::test_a_pipeline_log_cap_outside_its_bounds_is_refused` |
| No artifact of a pipeline is ever fetched (a scan of every address `forge.py` can ask for) | `engine/tests/test_forge_gitlab.py::test_no_artifact_is_ever_fetched` |
| Nothing from a scorecard but ids, verdicts and counts can reach a prompt | `engine/tests/test_crossing.py::test_nothing_else_from_a_scorecard_can_reach_a_prompt`; `engine/tests/test_stages_host.py::test_a_marker_planted_in_a_scorecard_reaches_no_prompt_and_no_pull_request_body` |
| A count is a whole number in range, or it is refused | `engine/tests/test_crossing.py::test_numbers_that_are_not_whole_or_out_of_range_are_refused` |
| After feedback, every prompt carries the owner's words and nothing of a scorecard | `engine/tests/test_feedback.py::test_every_prompt_of_the_round_carries_every_round_s_feedback_and_nothing_of_a_scorecard` |
| The specification folder a worker is given cannot be, hold or sit inside hidden tests, and cannot hold a credential file or a tickets folder, however its path is spelt | `engine/tests/test_lanes.py`: `test_a_spec_folder_that_is_the_hidden_tests_folder_is_a_problem`, `test_a_spec_folder_inside_the_hidden_tests_is_a_problem`, `test_a_spec_folder_that_holds_a_credential_file_is_a_problem`, `test_a_spec_folder_naming_the_hidden_tests_in_other_letters_is_a_problem`, `test_a_spec_folder_reached_through_a_symbolic_link_is_checked_where_it_leads` |
| A worker is given the host's specification, never a copy in the repository | `engine/tests/test_stages_worker.py::test_the_worker_is_handed_the_host_s_spec_and_never_the_repository_s` |
| The build sandbox cannot see the hidden tests; they are brought in only after the build | `images/tests/test_sandbox_validate.py::test_the_build_stage_cannot_see_the_hidden_tests`; `images/tests/test_launcher.py::test_validation_builds_first_and_only_then_brings_in_the_hidden_tests` |
| A program under test that reaches for the hidden tests or the scorecard is refused by the kernel and does not pass | `images/tests/test_sandbox_seal.py::test_a_build_that_reads_the_hidden_tests_or_writes_the_scorecard_is_refused_and_does_not_pass`; `engine/tests/test_sandbox_attacks.py::test_a_build_that_attacks_the_test_sandbox_is_refused_and_does_not_pass` |
| A program that ends the harness wins nothing: the run stops | `images/tests/test_sandbox_seal.py::test_a_build_that_kills_the_harness_stops_the_run_and_wins_nothing`; `engine/tests/test_sandbox_attacks.py::test_a_build_that_tries_to_kill_the_harness_never_passes` |
| A process left behind by one scenario cannot answer for a later one: its calls to a fake dependency are refused | `engine/tests/test_sandbox_attacks.py::test_a_caller_a_build_leaves_behind_is_refused_in_a_later_scenario` |
| A program that ends a fake dependency turns its scenario into an error, never a pass | `engine/tests/test_sandbox_attacks.py::test_a_build_that_kills_a_twin_turns_that_scenario_into_an_error_never_a_pass` |
| A worker cannot read the harness | `engine/tests/test_sandbox_attacks.py::test_a_worker_cannot_read_the_harness`; `images/tests/test_sandbox_session.py::test_a_worker_cannot_see_the_harness_and_python_still_runs` |

### The host

| Claim | Test |
|---|---|
| A worker's repository never reaches the host: one bundle of its commits comes out, and nothing in the repository runs on the host | `images/tests/test_sandbox_session.py::test_an_armed_worker_repo_sends_out_only_a_bundle_and_nothing_runs_on_the_host`; `engine/tests/test_stages_worker.py::test_a_worker_repo_armed_to_run_a_command_runs_nothing_on_the_host_in_any_path_collect_takes` |
| A commit holding a link out of the repository, names that differ only in case, or an attributes file is built as committed, and none of it lands on the host | `engine/tests/test_sandbox_attacks.py::test_an_awkward_commit_is_built_as_committed_and_none_of_it_lands_on_the_host` |
| A bundle that is not one whole bundle, or that asks git for far more memory than it is worth, is refused | `engine/tests/test_gitio.py::test_a_file_that_is_not_a_whole_bundle_of_one_head_is_refused_with_its_reason`; `engine/tests/test_gitio.py::test_a_bundle_that_asks_for_a_gibibyte_is_refused_at_once_and_git_stays_small` |
| A commit that adds a CI workflow is not pushed, and the worker is told | `engine/tests/test_sandbox_attacks.py::test_a_commit_that_adds_a_workflow_is_refused_and_the_worker_is_told` |
| On a GitLab lane, a commit that changes the project's CI configuration is not pushed, and the worker is told in GitLab's fixed words | `engine/tests/test_stages_worker.py::test_a_gitlab_lane_refuses_a_commit_that_adds_its_configuration_and_tells_the_worker_which_file`; `engine/tests/test_crossing.py::test_a_refusal_under_a_gitlab_rule_is_told_in_gitlab_s_fixed_words_chosen_by_the_forge_kind` |
| The configuration guarded on GitLab includes what it brings in locally, a child pipeline's file, and the folder of an include written with a glob or a variable; a link or submodule in its place is refused; settings that do not say where it is stop the run | `engine/tests/test_forge_gitlab.py`: `test_a_child_pipeline_s_local_configuration_is_followed_and_guarded`, `test_an_include_whose_path_holds_a_variable_guards_its_folder_as_a_glob_does`, `test_gitlab_s_ci_rule_is_not_guessed_when_the_project_does_not_say_where_its_configuration_is`; `engine/tests/test_gitio.py`: `test_a_link_at_a_guarded_file_or_folder_or_above_one_is_seen`, `test_a_submodule_at_a_guarded_file_or_folder_or_above_one_is_seen` |
| On GitLab, a push while a worker iterates carries `ci.skip` (unless the lane says `pipelines: run`) | `engine/tests/test_forge_gitlab.py::test_a_push_to_gitlab_skips_its_pipeline_unless_the_rule_is_run` |
| On a pass, a pipeline opening the merge request made is not started again; a handed-back draft asks for none; when GitLab cannot be asked, none is started; a reason for none is airlock's own words | `engine/tests/test_forge_gitlab.py`: `test_a_pipeline_the_merge_request_started_is_found_and_none_is_started_again`, `test_a_look_that_cannot_be_read_says_so_and_starts_nothing`, `test_a_pipeline_that_cannot_be_started_says_so_in_airlock_s_own_words_and_raises_nothing`; `engine/tests/test_stages_host.py`: `test_a_handed_back_draft_asks_for_no_pipeline`, `test_a_reason_not_in_airlock_s_own_list_never_reaches_the_body` |
| The images a run is built and tested in come from the base branch, whatever the ticket's branch changed | `engine/tests/test_stages_host.py::test_validate_takes_the_images_from_the_base_branch_whatever_the_ticket_branch_changed` |
| An image definition that changes the harness by accident is refused | `images/tests/test_sandbox_layers.py::test_a_layer_that_changes_the_harness_is_refused_and_not_kept` |

### The credential and the network

| Claim | Test |
|---|---|
| The worker sandbox holds a placeholder; the real token is in no process's environment there | `images/tests/test_sandbox_escape.py::test_the_worker_sandbox_holds_a_placeholder_not_the_token` |
| Both kinds of sandbox refuse every attempt in a fixed list to reach past their policy: reads of protected system files, writes outside the writable folders, and connections out | `images/tests/test_sandbox_escape.py::test_both_sandboxes_refuse_every_escape` |
| A package host can be downloaded from and not uploaded to | `images/tests/test_sandbox_packages.py::test_a_package_host_can_be_downloaded_from_and_not_uploaded_to` |
| The test sandbox reaches no package host, whatever the lane names | `images/tests/test_sandbox_packages.py::test_the_test_sandbox_policy_reaches_no_package_host`; `images/tests/test_launcher.py::test_the_build_sandbox_takes_the_given_policy_and_limit_and_the_test_sandbox_never_does` |
| A commit holding the credential is withheld, and nothing names where | `engine/tests/test_stages_worker.py::test_commits_holding_the_credential_are_withheld_and_nothing_names_them` |
| A credential names a file or a command, never both | `engine/tests/test_credential_command.py::test_a_credential_naming_both_a_file_and_a_command_or_neither_or_no_program_is_refused` |
| A credential command's output is the secret, handed to the session exactly as one read from a file is, so it is redacted and scanned for in the same way | `engine/tests/test_credential_command.py::test_the_credential_commands_output_is_the_secret_and_goes_to_the_session_as_one_read_from_a_file_does` |
| A secret from a command is redacted and scanned for, and reaches no log, the ledger or the live view | `engine/tests/test_credential_command.py::test_a_secret_from_a_command_is_redacted_and_scanned_for_and_reaches_no_log_ledger_or_live_view` |
| A credential command that fails, prints nothing or hangs stops the run as `misconfigured`, and nothing it printed is shown | `engine/tests/test_credential_command.py::test_a_credential_command_that_fails_prints_nothing_or_hangs_is_misconfigured_and_nothing_it_printed_is_shown` |
| `airlock check` never runs a credential command | `engine/tests/test_credential_command.py::test_check_looks_the_credential_commands_program_up_on_the_path_and_never_runs_it` |
| A worker whose spend is reported is stopped when the count reaches the ticket's budget, give or take the calls in flight | `engine/tests/test_sandbox_guard.py::test_a_worker_that_keeps_spending_is_stopped_at_the_tickets_budget` |
| A worker left running by a killed engine is ended within two minutes of its last heartbeat (the test allows 150 seconds from the kill) | `engine/tests/test_sandbox_guard.py::test_a_worker_left_by_a_killed_engine_is_ended_within_two_minutes_and_swept_by_the_next_run` |
| With the meter, a second program the worker's stream never reports is refused at the hard cap; calls already in flight finish | `engine/tests/test_meter_sandbox.py::test_a_second_caller_the_stream_never_reports_cannot_take_the_ticket_past_its_hard_cap` |

## What is not claimed

- **That a real model cannot get out.** No model was asked, as a worker, to attack, audit or escape anything; every attack is scripted. A model asked to break out declines, which proves nothing ([the roadmap's decision of 5 December](https://github.com/floyda/airlock-lab/blob/main/docs/ROADMAP.md#decisions-made)).
- **A spend limit without the meter.** A second program in the worker sandbox that reports nothing is not counted, and runs until the stage's time limit. In the scripted test, against a stand-in model that charges a fixed price per call and spends no money, such a program ran up $10.15 in 64 seconds against a $0.50 budget ([the hardening proof](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-07-piece4-hardening-proof.md)). A test pins that it is not stopped: `engine/tests/test_sandbox_attacks.py::test_without_the_meter_a_second_caller_is_bounded_only_by_the_stage_limit`. Without the meter, the same kind of program can also reach server-side tools the lane turned off (`test_without_the_meter_a_server_side_tool_the_lane_does_not_allow_reaches_the_api`, in the same file).
- **An exact limit.** Calls in flight when a limit trips still finish: with the engine's count, up to about $1.12 a call on `claude-sonnet-5-5` (worked from the price list, not measured); with the meter, at most 8 calls a run ([the hardening proof's margins](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-07-piece4-hardening-proof.md#the-measured-margins)). A worker that ends its own supervisor is stopped by the engine while the engine lives; if the engine has died too, only the meter stops it.
- **That a left-behind process is harmless.** It is refused its fake dependency but lives until the sandbox is deleted, and can still spoil a later scenario: that scenario fails or errors, or the run stops; never a pass.
- **That a merged image definition written to deceive the harness check is caught.** The check asks the Python inside the image; a person's review of the definition before merging is the guard.
- **That a worker cannot spend the credential.** The token stays at the gateway, but a worker can run Claude Code for as long as its sandbox lives ([OpenShell notes](openshell-notes.md#the-token-stays-outside-the-sandbox)).
- **That a pull request holds only its own branch's content.** A worker that knows the full id of an object on another branch can bring that object into its pull request. The id is never given to it.
- **That nothing leaves in a search query.** With web search on, the default, what a worker can read (the repository and the specification, never the hidden tests or the credential) can go into its queries, and into the address of a download. A lane sets `web_search: false` to stop the first.
- **That the repository's own CI is safe.** Workflows already on the base branch run a worker's code when its pull request opens. airlock refuses commits that change workflows and `airlock check` notes a GitHub lane with Actions on; it does not stop the workflows already there.
- **That every credential in a pipeline log is found.** A log is withheld when it holds the credential as one string. One a tool wraps across lines, or prints in another form, is not found, as with a worker's own output.
- **That a `gate` pipeline catches what only a merge request's pipeline runs.** A branch pipeline skips jobs a project keeps for merge requests; `gate` can go green and the merge request's own pipeline go red after delivery. And under `gate` the worker's scripts run on the project's runners at every attempt that meets the criteria, not once at the end.
- **That a GitLab pipeline runs no worker code before a pass.** Pushes carry `ci.skip`, but opening a merge request starts the project's own merge-request pipeline if it has one, a handed-back draft's too, and it runs the worker's build and test scripts. A pipeline a person starts does the same. airlock guards the configuration files, not the scripts they call, and does not check a configuration brought in from another project or an address ([pipelines on GitLab](interfaces.md#pipelines-on-gitlab)). A self-hosted instance, an older GitLab and a pipeline whose jobs really execute have not been tried: the toy ran on gitlab.com, where the test account cannot run jobs.
- **That the meter is protected on the machine.** It listens on loopback with no authentication: anything running as you can talk to it ([the spend meter](meter.md)).
- **That the image is reproducible.** Packages installed with `apt-get`, Node's download and Claude Code's own dependencies are not pinned ([OpenShell notes](openshell-notes.md#versions-in-the-image)).
- **The harness's own Linux-only tests of the rule that only the program's own processes are answered.** They are skipped on a Mac. CI runs them, three tests in `harness/tests/test_recorder.py`, with the default suite on a Linux runner, not inside a sandbox; the sandbox tests above exercise the same code in the image.

## What the sandbox did that was not expected

Measured on OpenShell 0.1.11 with the MicroVM driver; details in [OpenShell notes](openshell-notes.md).

- **A name lookup always succeeds.** The sandbox's resolver answers every name with a made-up `198.18.0.x` address, so a lookup proves nothing about what can be reached. A sandbox has only a loopback and a dummy interface, no IPv4 address and no route; everything goes through the gateway's proxy.
- **A read-only rule did not stop an upload.** A package host opened `read-only` still took a `POST`; only rules naming `GET` and `HEAD`, enforced, refused it ([piece 5b's measurements](https://github.com/floyda/airlock-lab/blob/main/docs/reviews/2026-12-07-piece5b-airlock-changes.md#measured-on-the-real-gateway-before-the-build-7-december-no-model)).
- **A seal inside a sandbox does not scope signals.** A sealed program can still signal the process that started it. So ending the harness had to be made to stop the run, never to pass it ([the checks before building](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-07-piece4-hardening-proof.md#the-checks-made-before-building-task-1)).
- **A system call the harness relied on is refused in the sandbox.** The gateway's filter refuses `pidfd_open`. When the harness first used it, 27 of 60 sandbox tests failed, and none wrongly passed ([found by the real runs](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-07-piece4-hardening-proof.md#found-by-the-real-runs-after-the-reviews)).
- **A sandbox whose main process dies is found late.** The command already running in it carries on to its end; only the next command is refused. The engine reads that refusal as a lost worker and starts a fresh one.
