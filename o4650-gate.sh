#!/usr/bin/env bash
set -euo pipefail
root=$PWD
tools_dir="$TMPDIR/o4650-tools"
mkdir -p "$tools_dir"/{bin,config,baseline}
ln -s "$root/node_modules/@anthropic-ai/claude-code-linux-x64/claude" "$tools_dir/bin/claude"
export PATH="$tools_dir/bin:$root/node_modules/.bin:$PATH"
export CLAUDE_CONFIG_DIR="$tools_dir/config"
export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
export CODEX_ACP="$root/node_modules/@agentclientprotocol/codex-acp/dist/index.js"
mv viainstall-upstream-package.json package.json
mv viainstall-upstream-lock.yaml pnpm-lock.yaml
mv viainstall-runner-types.d.ts viainstall-runner-question.d.ts "$tools_dir/"
mv o4650-baseline.tar.gz o4650-gate.sh "$tools_dir/"
claude --version
pnpm exec biome check --write hooks/acp/events.ts hooks/register.ts hooks/turn.ts hooks/world.ts tests/adapters/codex.test.ts tests/helpers.ts
printf 'O4650_FORMAT_DIFF_BEGIN\n'
git diff --binary -- hooks tests | gzip -c | base64
printf 'O4650_FORMAT_DIFF_END\n'
tar xf "$tools_dir/o4650-baseline.tar.gz" -C "$tools_dir/baseline"
mv "$tools_dir/baseline/tests" "$tools_dir/baseline-tests"
mkdir -p "$tools_dir/baseline/tests/adapters"
cp tests/adapters/codex.test.ts "$tools_dir/baseline/tests/adapters/"
cp tests/helpers.ts "$tools_dir/baseline/tests/"
set +e
claude plugin test "$tools_dir/baseline" < /dev/null > "$tools_dir/baseline.log" 2>&1
baseline_rc=$?
set -e
rg '\(fail\).*first step arriving during spawn|\(fail\).*cancelled codex prompt|^ [0-9]+ (pass|fail)' "$tools_dir/baseline.log"
test "$baseline_rc" -eq 1
rg -q '\(fail\).*first step arriving during spawn' "$tools_dir/baseline.log"
rg -q '\(fail\).*cancelled codex prompt' "$tools_dir/baseline.log"
npm run lint
npm run check:types
mkdir -p .claude-plugin/types
cp "$tools_dir/viainstall-runner-types.d.ts" .claude-plugin/types/claude-code.d.ts
cp "$tools_dir/viainstall-runner-question.d.ts" .claude-plugin/types/ask-user-question.d.ts
cat > .claude-plugin/types/claude-code-tools.d.ts <<'TYPEEOF'
import type { AskUserQuestionInput, BashInput } from './ask-user-question'
type SDKQuestion = AskUserQuestionInput['questions'][number]
type ToolQuestion = Omit<SDKQuestion, 'options'> & { options: SDKQuestion['options'][number][] }
declare module 'claude-code' {
  interface BuiltinToolInputs {
    AskUserQuestion: Omit<AskUserQuestionInput, 'questions'> & { questions: ToolQuestion[] }
    Bash: BashInput
    SendMessage: { to: string; message: string; summary?: string; notify_when_idle?: boolean }
  }
}
TYPEEOF
npm run typecheck
npm run validate > "$tools_dir/validate.log" 2>&1 || { tail -50 "$tools_dir/validate.log"; exit 1; }
rg 'Validation passed' "$tools_dir/validate.log"
npm run test > "$tools_dir/plugin.log" 2>&1 || { rg -n -C 5 '\(fail\)|error:' "$tools_dir/plugin.log" | head -100; tail -12 "$tools_dir/plugin.log"; exit 1; }
rg 'first step arriving during spawn|cancelled codex prompt|^ [0-9]+ (pass|fail)|^Ran ' "$tools_dir/plugin.log"
