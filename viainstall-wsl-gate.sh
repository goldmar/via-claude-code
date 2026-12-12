#!/usr/bin/env bash
set -euo pipefail
tool_root="$TMPDIR/viainstall-tools"
mkdir -p "$tool_root/bin" "$tool_root/config"
ln -s "$PWD/node_modules/@anthropic-ai/claude-code-linux-x64/claude" "$tool_root/bin/claude"
export PATH="$tool_root/bin:$PWD/node_modules/.bin:$PATH"
export CLAUDE_CONFIG_DIR="$tool_root/config"
export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
export CODEX_ACP="$PWD/node_modules/@agentclientprotocol/codex-acp/dist/index.js"
mv viainstall-upstream-package.json package.json
mv viainstall-upstream-lock.yaml pnpm-lock.yaml
mv viainstall-runner-types.d.ts viainstall-runner-question.d.ts viainstall-wsl-gate.sh "$tool_root/"
node -v
pnpm --version
claude --version
codex --version
npm run build:relay
git diff --exit-code -- relay/relay.mjs
sha256sum relay/relay.mjs
npm run validate > "$tool_root/validate.log" 2>&1 || { tail -80 "$tool_root/validate.log"; exit 1; }
rg 'Validation passed' "$tool_root/validate.log"
npm run lint
printf 'LINT_PASSED\n'
npm run check:types
node_modules/.bin/tsc -p relay
node_modules/.bin/tsc -p mcp
mkdir -p .claude-plugin/types
cp "$tool_root/viainstall-runner-types.d.ts" .claude-plugin/types/claude-code.d.ts
cp "$tool_root/viainstall-runner-question.d.ts" .claude-plugin/types/ask-user-question.d.ts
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
printf 'TYPECHECK_PASSED\n'
npm run test > "$tool_root/plugin.log" 2>&1 || { rg -n -C 5 '\(fail\)|error:' "$tool_root/plugin.log" | head -100; tail -12 "$tool_root/plugin.log"; exit 1; }
rg 'a tool call still running at the hold|real hook turn|^ [0-9]+ (pass|fail)|^Ran ' "$tool_root/plugin.log"
npm run test:relay > "$tool_root/relay.log" 2>&1 || { rg '^✖|^ℹ' "$tool_root/relay.log"; tail -65 "$tool_root/relay.log"; exit 1; }
printf 'RELAY_RESULTS\n'
rg 'stopped run cancels|^ℹ (tests|pass|fail|skipped)' "$tool_root/relay.log"
printf 'RELAY_SKIP_REASONS\n'
rg '^﹣.* # ' "$tool_root/relay.log" | sed 's/^.* # //' | sort | uniq -c
npm run test:mcp > "$tool_root/mcp.log" 2>&1 || { tail -50 "$tool_root/mcp.log"; exit 1; }
printf 'MCP_RESULTS\n'
rg '^ℹ (tests|pass|fail|skipped)' "$tool_root/mcp.log"
