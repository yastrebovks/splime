#!/usr/bin/env bash
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd -P)"
ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
if [ -z "${SPL_GOLDEN_PYTHON:-}" ]; then
  exec uv run --no-project --with-editable "$ROOT/spl[context]" --with-editable "$ROOT/spl-server" --with mcp==2.3.0 --with pandas==2.2.3 --with openpyxl==3.1.5 --with openai==3.59.0 \
    python -c 'import os,sys;os.environ["SPL_GOLDEN_PYTHON"]=sys.executable;os.execv(sys.argv[1],sys.argv[1:])' "$0" "$@"
fi
PYTHON="$SPL_GOLDEN_PYTHON"
if [ "${SPL_GOLDEN_LINUX_TINY:-0}" = 1 ] && [ "$(uname -s)" != Linux ]; then
  echo 'SPL_GOLDEN_LINUX_TINY=1 requires Linux.' >&2
  exit 2
fi
failed=0
for script in "$ROOT"/qa/golden/gp[0-9]*_*.py; do
  if [ "${SPL_GOLDEN_DOCKER:-0}" != 1 ]; then
    case "$(basename "$script")" in
      gp41_docker_sandbox.py|gp42_sandbox_network.py|gp64_task_models.py)
        echo "$(basename "$script") NOT_RUN: Docker execution is outside the selected native-only authorization scope."
        continue
        ;;
    esac
  fi
  if [ "${SPL_GOLDEN_LINUX_TINY:-0}" = 1 ]; then
    case "$(basename "$script")" in
      gp1[89]_*|gp2[0-7]_*)
        echo "$(basename "$script") NOT_RUN: authorized Linux tiny-only gate; large chat/embedding profiles are qualified on macOS."
        continue
        ;;
    esac
  fi
  if ! "$PYTHON" "$SCRIPT_DIR/native_scope.py" run "$script"; then failed=1; fi
done
exit "$failed"
