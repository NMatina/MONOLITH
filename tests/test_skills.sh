#!/usr/bin/env bash
# MONOLITH skills: the 3-times detector, "should I make a skill?", saving with versions, the neural-net side. No network, no root.
set -u
cd "$(dirname "$0")/.."
T=$(mktemp -d); export HOME="$T" MONO_DATA="$T/monolith" MONOLITH_MEMORY_URL="http://127.0.0.1:9"
pass=0; fail=0
ok() { if eval "$2"; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL: $1"; fi; }
A="python3 agent/monolith-agent.py"
L="$MONO_DATA/state/agent/actions.jsonl"
mkdir -p "$MONO_DATA/state/agent" "$T/.agents/skills"
cp -r skills/how-to-make-a-skill "$T/.agents/skills/"
py() { python3 -c "
import importlib.machinery as m,importlib.util as u,sys,json
l=m.SourceFileLoader('a','agent/monolith-agent.py');s=u.spec_from_loader('a',l);a=u.module_from_spec(s);l.exec_module(a)
$1"; }

ok "similar commands match" '[ "$(py "print(a._sig(\"run_command\",{\"command\":\"sudo git pull --rebase\"}))")" = "run:git pull" ]'
ok "same site matches" '[ "$(py "print(a._sig(\"browser_open\",{\"url\":\"https://www.sdfish.com/x?y\"}))")" = "browser_open:sdfish.com" ]'
ok "similar searches match" '[ "$(py "print(a._sig(\"web_search\",{\"query\":\"best tide chart Ensenada\"}))")" = "$(py "print(a._sig(\"web_search\",{\"query\":\"Ensenada tide\"}))")" ]'

now=$(date +%s)
for k in 1 2; do t=$((now - 90000 * k))
  printf '{"t":%d,"p":"old%d","tool":"run_command","sig":"run:uname","args":"{}"}\n{"t":%d,"p":"old%d","tool":"run_command","sig":"run:hostname","args":"{}"}\n' $t $k $((t+20)) $k >> "$L"
done
ok "twice is not enough" '[ -z "$(py "print(a.skill_detect(announce=True))")" ]'
$A call run_command '{"command":"uname -a"}' > "$T/o1"
$A call run_command '{"command":"hostname"}' > "$T/o2"
ok "the 3rd time, the agent is told to ask" 'grep -q "should I make a skill" "$T/o2"'
ok "it says 3rd, not 3th" 'grep -q "the 3rd time" "$T/o2"'
ok "failed actions do not count" 'n=$(wc -l < "$L"); $A call run_command "{\"command\":\"ls /no-such-folder-x\"}" >/dev/null; [ "$(wc -l < "$L")" = "$n" ]'
ok "it names the run of actions" 'grep -q "uname" "$T/o2" && grep -q "hostname" "$T/o2"'
ok "asked only once" '[ -z "$(py "print(a.skill_detect(announce=True))")" ]'
CID=$(py "import json;c=json.load(open('$MONO_DATA/state/agent/skill-candidates.json'));print([k for k,v in c.items() if v['status']=='pending' and '>' in v['pattern']][0])")
ok "suggestions list it" '$A call skill_suggestions | grep -q "$CID"'
ok "yes gives the how-to" '$A call skill_answer "{\"id\":\"$CID\",\"answer\":\"yes\"}" | grep -q "how-to-make-a-skill"'
ok "bad names are refused" '$A call skill_save "{\"name\":\"Bad Name\",\"description\":\"x\",\"instructions\":\"y\"}" | grep -q "lowercase"'
ok "built-in skills are protected" '$A call skill_save "{\"name\":\"how-to-make-a-skill\",\"description\":\"x does y. Use when z.\",\"instructions\":\"1. do the thing carefully and check it worked fine\"}" | grep -q "built into"'
ok "secrets are refused" '$A call skill_save "{\"name\":\"x-y\",\"description\":\"x. Use when y.\",\"instructions\":\"1. set api_key=abcdef1234567890 and go on with the rest\"}" | grep -q secret'
INS='1. run_command uname -a and read the kernel.\n2. run_command hostname.\nSuccess: both print one line.'
ok "a skill is saved" '$A call skill_save "{\"name\":\"machine-id-check\",\"description\":\"Shows the kernel and host name. Use when the user asks which machine or kernel this is.\",\"instructions\":\"$INS\",\"pattern_id\":\"$CID\"}" | grep -q "v1.0 saved"'
F="$T/.agents/skills/machine-id-check/SKILL.md"
ok "as a standard SKILL.md" 'head -1 "$F" | grep -q "^---$" && grep -q "^name: machine-id-check$" "$F" && grep -q "^description: Shows" "$F"'
ok "it remembers the pattern it came from" 'grep -q "monolith-pattern: \"run:uname > run:hostname\"" "$F"'
ok "the suggestion is marked made" '[ "$(py "import json;print(json.load(open(\"$MONO_DATA/state/agent/skill-candidates.json\"))[\"$CID\"][\"status\"])")" = made ]'
ok "improving it bumps the version by .1" '$A call skill_save "{\"name\":\"machine-id-check\",\"description\":\"Shows the kernel and host name. Use when asked which machine this is.\",\"instructions\":\"$INS\"}" | grep -q "v1.1 saved" && grep -q "version: \"1.1\"" "$F"'
ok "the pattern survives the update" 'grep -q "monolith-pattern" "$F"'
ok "skill_list shows it" '$A call skill_list | grep -q "machine-id-check (v1.1)"'
ok "skill_get opens it" '$A call skill_get "{\"name\":\"machine-id-check\"}" | grep -q "run_command hostname"'
ok "a made skill is not suggested again" 'printf "{\"t\":%d,\"p\":\"z\",\"tool\":\"run_command\",\"sig\":\"run:uname\",\"args\":\"{}\"}\n{\"t\":%d,\"p\":\"z\",\"tool\":\"run_command\",\"sig\":\"run:hostname\",\"args\":\"{}\"}\n" $now $now >> "$L"; [ -z "$(py "print(a.skill_detect(announce=True))")" ]'
for k in 1 2 3; do printf '{"t":%d,"p":"s%d","tool":"draw_image","sig":"draw_image:z-image-turbo","args":"{}"}\n' $((now - 4000 * k)) $k >> "$L"; done
SID=$(py "a.skill_detect();import json;c=json.load(open('$MONO_DATA/state/agent/skill-candidates.json'));print([k for k,v in c.items() if v['pattern']=='draw_image:z-image-turbo'][0])")
ok "one action on 3 occasions is a habit too" '[ -n "$SID" ]'
ok "not now snoozes it" '$A call skill_answer "{\"id\":\"$SID\",\"answer\":\"not now\"}" | grep -q "not now" && [ -z "$(py "print(a.skill_detect(announce=True))")" ]'
ok "never means never" '$A call skill_answer "{\"id\":\"$SID\",\"answer\":\"never\"}" | grep -q never'
ok "one action looped in one sitting is not a habit" 'py "
evs=[{\"t\":1000+i,\"p\":\"q\",\"sig\":\"edit_file:x/*.py\",\"args\":\"\"} for i in range(5)]
print(len(a._patterns(evs)[0]))" | grep -qx 0'
ok "how-to-make-a-skill is a valid skill" 'python3 -c "
import re;t=open(\"skills/how-to-make-a-skill/SKILL.md\").read();m=re.search(r\"^description: (.+)$\",t,re.M)
assert re.search(r\"^name: how-to-make-a-skill$\",t,re.M) and m and len(m.group(1))<=1024 and \"<\" not in m.group(1)"'
ok "every shipped skill has name + description" 'for f in skills/*/SKILL.md; do n=$(basename $(dirname $f)); grep -q "^name: $n$" $f && grep -q "^description: ." $f || exit 1; done'
ok "skill tools are in Hands and MCP" '[ "$($A tools | grep -c "^skill_")" = 5 ]'
ok "base prompt tells agents about skills" 'grep -q "should I make a skill" prompts/base.md'
ok "neural net: a skill becomes a neuron wired to the library" 'MONO_USER=$(id -un) MONO_HOME="$T" python3 -c "
import importlib.machinery as m,importlib.util as u
l=m.SourceFileLoader(\"mm\",\"tools/monolith-memory\");s=u.spec_from_loader(\"mm\",l);mm=u.module_from_spec(s);l.exec_module(mm)
db={}; edges=[]
mm.rest=lambda path,*a,**k: ([{\"slug\":x} for x in db if x in path] if \"slug=eq.\" in path else [v for v in db.values() if \"skill:demo\" in v.get(\"tags\",[]) and v.get(\"status\")==\"active\"])
mm._tolerant=lambda path,method,row,**k: db.__setitem__(row[\"slug\"],row) if method==\"POST\" else None
mm.link=lambda b: edges.append((b[\"from\"],b[\"to\"],b[\"type\"]))
r=mm.skill_neuron({\"name\":\"demo\",\"description\":\"d\",\"body\":\"b\"})
assert r[\"was\"]==\"created\" and db[\"skill-demo\"][\"kind\"]==\"skill\" and \"skill-library\" in db, r
assert (\"skill-demo\",\"skill-library\",\"part_of\") in edges
assert mm.skill_neuron({\"name\":\"demo\",\"description\":\"d\",\"body\":\"b\"})[\"was\"]==\"unchanged\"
"'
ok "dashboard has the skills panel" 'grep -q "/skills/state" dashboard/monolith-dashboard.py && python3 -m py_compile dashboard/monolith-dashboard.py'
rm -rf "$T"
echo "skills: $pass passed, $fail failed"; [ $fail -eq 0 ]
