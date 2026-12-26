"""Run the plugin in disposable directories. No real assistant prompts."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json,os,sqlite3,subprocess,sys

def run(*cmd):
    print("+", *cmd,flush=True)
    subprocess.run(cmd,env=env,check=True)

def seed(home):
    base=home/'.codex'
    base.mkdir(exist_ok=True)
    (home/'sample').mkdir(exist_ok=True)
    file=base/'example.jsonl'
    messages=[dict(type="response_item",payload=dict(type="message",role=role,content=role+str(i)))
              for i in range(12) for role in ("user","assistant")]
    file.write_text(''.join(json.dumps(m)+'\n' for m in messages))
    with sqlite3.connect(base/'state_5.sqlite') as db:
        db.execute("""CREATE TABLE threads(id PRIMARY KEY,name,title,cwd,updated_at,archived,rollout_path,
            first_user_message,preview,thread_source,originator,model,reasoning_effort)""")
        db.execute("INSERT INTO threads VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("sample-thread","","Example",str(home/'sample'),1701000000,0,str(file),"Sample","Preview","user","desktop","demo","medium"))

with TemporaryDirectory(prefix="poly-smoke-") as tmp:
    home=Path(tmp).resolve()
    env={key:os.environ[key] for key in ("PATH","LANG","TMPDIR","LC_ALL") if key in os.environ}
    env.update(HOME=str(home),CODEX_HOME=str(home/'.codex'),PYTHONDONTWRITEBYTECODE='1',PYTHONUTF8='1')
    run(sys.executable,"-B","-m","unittest","discover","-s","tests")
    run("node","tests/verify_plugin.mjs")
    run("node","tests/preview.mjs")
    for name in ["check_ui.cjs","skills.cjs","sidebar.cjs","library.cjs","hot-state.mjs","navigation.cjs","reading.cjs","submission.cjs","references.mjs","locations.mjs","attachments.cjs"]:
        run("node","tests/"+name)
    run("node","deepseek/tests/independent.mjs")
    run("node","scix/tests/flow.mjs")
    seed(home)
    run("node","tests/pair.mjs","build/codex/plugins/agent-hub","build/antigravity")
