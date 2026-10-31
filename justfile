set positional-arguments

# Поставить утилиты в ~/.local. Без имён ставит все пакеты.
install *names:
    #!/bin/bash
    set -euo pipefail
    just _stow install "$@"

# Убрать утилиты из ~/.local. Без имён убирает все пакеты.
uninstall *names:
    #!/bin/bash
    set -euo pipefail
    just _stow uninstall "$@"

[private]
_stow action *names:
    #!/bin/bash
    set -euo pipefail
    action=$1
    shift
    if [ $# -eq 0 ]; then
        shopt -s nullglob
        names=(*/)
        if [ ${#names[@]} -eq 0 ]; then
            echo "no utilities" >&2
            exit 1
        fi
        set -- "${names[@]%/}"
    fi
    case $action in
        install) stow "$@" ;;
        uninstall) stow -D "$@" ;;
        *) echo "unknown action: $action" >&2; exit 2 ;;
    esac
