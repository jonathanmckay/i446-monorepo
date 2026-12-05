# mouse-reset.zsh: turn every terminal mouse-reporting mode off at each prompt.
#
# A full-screen program (fzf/dtd, curses forms, a TUI) turns mouse reporting on
# and is supposed to turn it off on exit. When it crashes, is killed, or exits
# mid-action, the mode stays on and every wheel tick or click afterwards types
# ESC[<64;38;42M-style junk into whatever reads the keyboard next: the shell,
# the next program, a text box (JM 2026-12-05, "keep dtd and other text boxes
# from filling up with junk").
#
# precmd runs just before each prompt is drawn, i.e. only when no program owns
# the terminal, so this never fights a program that wants the mouse.
#   1000 click  1002 drag  1003 any-motion  1005/1006/1015 report encodings
# Sourced from ~/.zshrc on every Mac:
#   source ~/i446-monorepo/dotfiles/zsh/mouse-reset.zsh
_jm_mouse_reset() {
  [[ -t 1 ]] && printf '\033[?1000l\033[?1002l\033[?1003l\033[?1005l\033[?1006l\033[?1015l'
}
autoload -Uz add-zsh-hook
add-zsh-hook precmd _jm_mouse_reset
