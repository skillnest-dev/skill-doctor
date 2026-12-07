# skill-doctor

**Find out why your Claude Code skills don't load or don't trigger, and fix them.**

Most skill failures are silent. A file named `skill.md` instead of `SKILL.md`, an unquoted colon in the description, `allowed_tools` instead of `allowed-tools`, or a description that never says *when* to use the skill: Claude Code shows no error. The skill just never runs.

skill-doctor scans every skill you have installed (personal, project and plugin), explains each problem in plain words, fixes what can be fixed and rewrites descriptions so Claude actually picks them up.

**New in 1.1: improve mode.** Point it at a skill you wrote and it benchmarks it against the most similar published skills (via the free [SkillNest API](https://skillnest.dev/api/)), runs the same safety scan SkillNest runs every week, and proposes concrete changes: a sharper trigger description, structure fixes, and anything that would get the skill flagged before you publish it. Then it **measures** the rewrite: it runs your skill in fresh headless Claude Code sessions against prompts that should and shouldn't load it, and keeps iterating until the new description beats the old one. AI improving AI, with numbers instead of vibes.

```
> why isn't my sql-formatter skill triggering?

! sql-formatter  ~/.claude/skills/sql-formatter/SKILL.md
   ! "allowed_tools" is a typo for "allowed-tools" (line 4)
     Unknown keys are ignored without any error, so this setting does nothing.
   ! disable-model-invocation: true, so Claude never picks this skill up on its own
     It only runs when typed as /sql-formatter.
```

## Install

**As a plugin** (inside Claude Code):

```
/plugin marketplace add skillnest-dev/skill-doctor
/plugin install skill-doctor@skillnest
```

**Or copy the skill folder:**

```bash
git clone https://github.com/skillnest-dev/skill-doctor.git
cp -r skill-doctor/skills/skill-doctor ~/.claude/skills/
```

Start a new Claude Code session afterwards (skills are read at startup).

## Use

Just ask in plain words:

- "Why isn't my pdf skill triggering?"
- "Check my skills"
- "Audit the skills in this project"
- "I just wrote a skill, is the SKILL.md OK?"
- "Rewrite the description of my test-writer skill so it triggers"
- "Improve my changelog skill: how does it compare with similar ones?"
- "Is this skill safe to publish?"

skill-doctor runs the checker, reports by skill (errors first), asks before changing anything, and re-runs the check after fixing. It never edits skills installed by plugins; it drafts an issue for the plugin author instead.

The checker also works on its own, without Claude:

```bash
python3 skills/skill-doctor/scripts/check_skills.py            # all installed skills
python3 skills/skill-doctor/scripts/check_skills.py ./my-skill # one skill or a skills folder
python3 skills/skill-doctor/scripts/check_skills.py --json     # for CI
```

It exits with code 1 when it finds errors, so you can drop it into CI for a skills repo. Python 3.8+, standard library only.

Improve mode on its own:

```bash
python3 skills/skill-doctor/scripts/improve_skill.py ./my-skill --peers 5   # JSON: safety scan + similar skills
python3 skills/skill-doctor/scripts/improve_skill.py ./my-skill --offline   # safety scan only, no network
```

It makes plain GET requests to skillnest.dev (one for the index, one per peer) and never sends your files anywhere.

Trigger eval on its own (beta; needs the `claude` CLI, signed in; each prompt is one short headless session):

```bash
python3 skills/skill-doctor/scripts/trigger_eval.py ./my-skill --evals evals.json
python3 skills/skill-doctor/scripts/trigger_eval.py ./my-skill --evals evals.json --description "candidate text"
```

`evals.json` is a list of `{"prompt": "...", "should_trigger": true|false}`. Output: recall, false-trigger rate and per-prompt results.

## What it checks

| Won't load | Loads, but won't trigger or a setting does nothing |
|---|---|
| `skill.md` / `Skill.md` instead of `SKILL.md` | Description never says *when* to use the skill |
| SKILL.md nested too deep to be discovered | Description too short, or trigger cut off past the listing limit |
| Blank line or BOM before `---`, unclosed frontmatter | `disable-model-invocation: true` or `paths:` hiding the skill |
| Unquoted `: `, tabs, unclosed quotes, duplicate keys | Typo'd keys: `allowed_tools`, `when-to-use`, `argument_hint`... |
| Missing, empty or over-long `description` | `version` / `author` at top level (breaks claude.ai uploads) |
| Invalid `name` (uppercase, spaces, too long) | Two skills with the same name, or descriptions that compete |
| Credentials in SKILL.md | Referenced `scripts/` or `references/` files that don't exist |
| | Machine-specific paths, empty body, SKILL.md over 500 lines |

Rules follow the [Agent Skills specification](https://agentskills.io/specification) and Claude Code's skill documentation. The full list is in [references/rules.md](skills/skill-doctor/references/rules.md), and the description guide Claude follows when rewriting is in [references/description-guide.md](skills/skill-doctor/references/description-guide.md).

## Related

- [SKILL.md Validator](https://skillnest.dev/tools/skill-md-validator/): the same checks in your browser, for a single file.
- [Skill Safety Checker](https://skillnest.dev/tools/skill-safety-checker/): the safety scan for any public GitHub skill, in your browser.
- [SkillNest API](https://skillnest.dev/api/): free JSON data on every listed skill, including safety scan results.
- [SkillNest](https://skillnest.dev): a searchable directory of 1,000+ Claude Code skills.

## License

MIT
