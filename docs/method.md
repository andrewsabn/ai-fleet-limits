# Operating a fleet of AI agents

[Русский](ru/method.md)

## Select by task complexity and risk

Define classes of work and list a primary worker and backups for each. Use complexity, uncertainty and consequences to set the required skill. Repetitive work can be extensive and still suit a smaller model. A short change can call for a stronger model when it affects permissions or data.

For consequential work, the lead assigns a controller as described in [the next section](#pair-each-executor-with-a-controller). Judge the result from independent measurements. Re-run the tests, inspect the changed artifact and check the recorded evidence. The executor's report gives you places to look.

## Pair each executor with a controller

The process names roles: the lead plans, assigns and accepts work; the executor does it; the controller reviews it independently; the researcher collects facts with evidence; the bulk role does repetitive mechanical work. Each role in `fleet.json` names the role that controls its work.

Run the controller on a model from a different provider than the executor. Models from one provider tend to share blind spots and miss the same defects. If the only qualified controller comes from the executor's provider, a third check by a model from another provider is mandatory before acceptance. The controller needs at least the executor's capability on that class of work. If the fleet cannot supply one, raise the gap with the owner before accepting the work.

## Limit review rounds per finding

Agree a limit on review rounds per finding in advance, for example no more than four new full rounds. A round is one fix by the executor and one re-check by the controller. When a finding reaches the limit, stop the loop. The lead reassigns the finding to a stronger executor, changes the approach or brings the round history to the owner. Repeating the same round rarely changes the outcome.

A defect of a new class found during a re-check does not extend the old finding. Record it as a new finding with its own priority and its own round count.

## Set effort by task risk

Effort is the reasoning level a worker runs at: `low`, `medium`, `high` or `xhigh`. Each role in `fleet.json` sets a default. The lead raises or lowers it for a task by risk, not by size.

- High: money, security and access, and the first draft of a solution, where a mistake shapes the work that follows.
- One level lower: narrow return rounds, where the executor fixes named findings, and the review of a single finding.
- Low: bulk mechanical work with a clear automatic check.

A narrow round asks a narrow question about evidence that already exists, so a lower level keeps acceptance intact and saves quota. In our measurement on runs of an executor and a controller from one provider, the median per task was about 78 thousand tokens for the controller at the high level against about 174 thousand at the maximum level (45 and 382 tasks), and about 120 thousand against about 184 thousand for the executor (16 and 369 tasks). Keep the high level for any round that touches money or security.

## Define the lead's authority

| The lead may act within the agreed scope | The owner must say yes first |
|---|---|
| Check quotas, run routine local verification, assign ready work and use eligible backups | Expand scope or access, change approved hierarchy or spending rules, buy credits, or take an irreversible or external action |
| Pause a worker after a quota refusal, continue with an eligible alternative and record the reason | Resume with new permissions or accept work that lacks the required independent review |

Escalate a denial by the runtime or permission system to the owner. Include the denied operation, the reason if available and the impact. Respect the control while the owner resolves it. Keep decisions, reassignments and measured outcomes in a local journal.

## Measure, plan and notify

1. Sample hourly. Keep readings in UTC and show their age and source in the owner's summary. Use `--plan` for the regular fleet summary, including capacity gaps and any decisions the owner needs to make.
2. A remaining balance jump greater than 3 percentage points indicates a reset. A fixed window can also reset when two readings bracket the old deadline and the new reading supplies a future deadline. An advancing date before expiry is insufficient evidence. Set `rolling: true` for windows where advancing dates do not establish resets. A large refill can still trigger a jump, so validate it against the timeline when investigating.
3. For unreliable weekly sources set `trust_hint: false`. Once a reset is observed, estimate the next deadline as the last detected reset plus the configured period. Until then the deadline is unknown. When the estimate expires without confirmation, wait for another reading. Provider timestamps sometimes disagree with resets by days. Assign useful work early when the evidence supports spare capacity.
4. Aim for 0–2% left at the weekly reset. Required pace is `max(0, (remaining − 1) / hours left)`. Actual pace uses the oldest and newest readings within the last six hours of the current cycle, with at least one hour between them. Forecast `remaining − actual pace × hours left`. Above 2% means spend, from 0% through 2% means on target, and a negative projection means conserve. At 5% or less in a shorter window, wait for quota to return. Stale or blocked readings prevent selection.
5. Run `--alerts` after each measurement. Early signals come first. By default a weekly window gets a signal 36 hours before the reset if the forecast leftover is above 15%, and 24 hours before if it is above 10%. A signal means start loading the pool: give it useful work while there is still time to spend the balance. Set the tiers in `thresholds.signals`. Inside the last six hours the expiry alert takes over and fires if the forecast is above 5%. Both use current remaining quota as a fallback when actual pace is unknown. Signals and expiry warnings can recur. A newly detected reset produces one waste notice per database. `--wasted` gives a 14-day weekly history by default and remains available after the alert. The last measured pre-reset balance estimates the amount wasted. With sparse measurements the final balance and exact reset time may be unknown.
6. Record the wasted amount in the next owner summary and relay time-sensitive alerts promptly through the owner's preferred channel. The CLI prints alerts locally. A runner can send them through a separately authorized delivery channel. The database marks waste notices during report generation. Use `--wasted` to recover a notice if delivery fails.

## Handle resets

Scheduled resets run under automatic control. The hourly measurement detects each one by the jump in remaining quota, and the plan, signals and alerts work toward the next one. A sudden reset outside the schedule cannot be planned for, although the next measurement still records it. Do not trust the reset time a provider reports. Treat it as a hint and check it against the measured history.

Gifted and manual resets are invisible to automatic control. A provider may grant an extra reset, or an account may offer one to trigger by hand. The operator reports each such reset to the lead and performs it personally. Before a manual reset, spend the pool to zero, since whatever remains is lost at the reset. Record the reset in the journal so that the jump it causes is not read as a scheduled reset.

## When a provider filter stops a task

A provider's filter sometimes stops a legitimate task because of its wording, for example a security test or domain terms that resemble a risky request. Rephrase the task neutrally: state the goal, the artifact and the acceptance check in plain technical terms and drop wording the work does not need. Do not work around the provider's rules by disguising the intent or splitting the task to hide its purpose. If the neutral wording is refused again, stop and escalate to the owner with the refused request and the reason given.

## Use quota to choose among qualified workers

Pass eligible candidates to `--pick` in preference order and estimate the task's cost in percentage points. A role name expands into its workers in their configured order, and the output starts with the role's effort and controller. Set `enabled: false` on a provider or worker to exclude it from selection. The score starts at 100 and subtracts 10 per position after first. It adds 0.3 times the lowest weekly forecast, using remaining quota if a forecast is missing. With no weekly window it uses the narrowest remaining quota. It subtracts 40 if a weekly window calls for conservation. The choice requires more than the configured floor in every known window after the task. Candidate order breaks ties. The lead qualifies the candidates and controller before scoring.

## Configure by role, not by model

Providers retire models and release new versions. Keep the process, prompts and journal in terms of roles. `fleet.json` maps each role to an effort level, a controlling role and an ordered list of workers. Keep each model identifier in one place, such as the worker's entry (the monitor ignores fields it does not use) or the runner's own settings. When a model is retired, change that line and re-check the pairs: the controller must still come from a different provider than the executor. The roles, the method and the acceptance rules stay the same. Record the change and its date in the journal.

## Revisit the hierarchy with evidence

Keep one record per completed job with the task class, worker, model family and version, acceptance attempts, controller findings, measured consumption and elapsed time. Compare like jobs with comparable permissions, tool access and acceptance criteria. Review the latest sample after each weekly reset or after a model change.

For a sample change to one task class, the owner could weight relevant benchmark scores at 30% and local evidence at 70%. Rate local performance using 60% first-pass acceptance, 30% controller quality score and 10% cost efficiency, all on a 0–100 scale. Set a minimum sample and require controllers from another provider before trusting a change. For example, an agent with benchmark 78 and local 90 scores 86.4. An agent with benchmark 90 and local 80 scores 83. If the first agent has passed the local quality gates on enough comparable work, propose promoting it for that class. Keep the previous ordering until the owner approves. Record the measurements, decision and date in the journal.
