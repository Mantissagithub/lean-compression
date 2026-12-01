#!/bin/sh
# compiles a file the way grading does and prints what grading reads from it: every error, each public
# theorem with its axioms, and the whole file's heartbeats (elaboration made synchronous, so proofs
# checked on other threads still count)
f=${1:-/workspace/Task.lean}
probe=/tmp/heartbeats_probe.lean
n=$(grep -nE '^(public[[:space:]]+)?(meta[[:space:]]+)?import[[:space:]]' "$f" | tail -n 1 | cut -d: -f1)
{
  head -n "$n" "$f"
  printf '\nset_option Elab.async false\n#eval show IO Unit from do IO.println s!"HB_START {← IO.getNumHeartbeats}"\n'
  tail -n +"$((n + 1))" "$f"
  printf '\n#eval show IO Unit from do IO.println s!"HB_END {← IO.getNumHeartbeats}"\n'
  printf '\nopen Lean Elab Command in\n#eval show CommandElabM Unit from do\n'
  printf '  for (name, info) in (← getEnv).constants.map₂.toList do\n'
  printf '    if info matches .thmInfo _ && !isPrivateName name && !name.isInternalDetail then\n'
  printf '      let axioms ← liftCoreM <| collectAxioms name\n'
  printf '      IO.println s!"PUBLIC_THM {name} AXIOMS {axioms.toList}"\n'
} > "$probe"
cd /root/project || exit 2
out=$(lake env lean "$probe" 2>&1)
code=$?
printf '%s\n' "$out" | grep -v '^HB_'
start=$(printf '%s\n' "$out" | sed -n 's/^HB_START //p')
end=$(printf '%s\n' "$out" | sed -n 's/^HB_END //p')
[ -n "$start" ] && [ -n "$end" ] && echo "heartbeats: $(( (end - start) / 1000 ))"
exit $code
