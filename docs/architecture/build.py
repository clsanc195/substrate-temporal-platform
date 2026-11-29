"""Builds the architecture page.

    python3 docs/architecture/build.py

Reads page_head.html (title and styles) and page_body.html (text and
diagrams), generates the code sections from the real source files so the
excerpts and line numbers cannot drift, and writes two files next to itself:

    index.html      a complete page; open it in a browser
    fragment.html   the same content without the document wrapper, for
                    publishing where the host adds its own
"""
import html, pathlib, re

HERE = pathlib.Path(__file__).resolve().parent
REPO = str(HERE.parent.parent)

KW = r"async|await|def|class|return|if|not|else|elif|while|try|except|finally|with|as|for|in|raise|continue|global|lambda|True|False|None|and|or|import|from|is"
TOKEN = re.compile(r"""(?P<s>[fFrRbB]?"(?:\\.|[^"\\])*"|[fFrRbB]?'(?:\\.|[^'\\])*')|(?P<d>^\s*@[\w.]+)|(?P<k>\b(?:%s)\b)""" % KW)

def src(path): return open(f"{REPO}/{path}").read().split("\n")

def split_comment(line):
    q = None; i = 0
    while i < len(line):
        c = line[i]
        if q:
            if c == "\\": i += 1
            elif c == q: q = None
        elif c in "\"'": q = c
        elif c == "#": return line[:i], line[i:]
        i += 1
    return line, ""

def hl_code(code):
    out = []; pos = 0
    for m in TOKEN.finditer(code):
        out.append(html.escape(code[pos:m.start()], quote=False))
        cls = "s" if m.group("s") else "d" if m.group("d") else "k"
        out.append(f'<span class="tk-{cls}">{html.escape(m.group(0), quote=False)}</span>')
        pos = m.end()
    out.append(html.escape(code[pos:], quote=False))
    return "".join(out)

def filetag(path): return f'<div class="row tag"><span class="ln"></span><span class="lc">{html.escape(path)}</span></div>'

def render(path, ranges, mark=(), python=True, tag=False):
    lines = src(path); rows = [filetag(path)] if tag else []; first = True
    for a, b in ranges:
        chunk = lines[a - 1:b]
        indent = min(len(l) - len(l.lstrip()) for l in chunk if l.strip())
        if not first:
            rows.append('<div class="row gap"><span class="ln">⋮</span><span class="lc"></span></div>')
        first = False; in_doc = False
        for n, raw in enumerate(chunk, start=a):
            line = raw[indent:] if raw.strip() else ""
            if not python:
                code, com = (line, "") if not line.startswith("#") else ("", line)
                body = html.escape(code, quote=False) + (f'<span class="tk-c">{html.escape(com, quote=False)}</span>' if com else "")
            elif in_doc:
                body = f'<span class="tk-c">{html.escape(line, quote=False)}</span>'
                if '"""' in line: in_doc = False
            elif line.strip().startswith('"""'):
                body = f'<span class="tk-c">{html.escape(line, quote=False)}</span>'
                if line.count('"""') == 1: in_doc = True
            else:
                code, com = split_comment(line)
                body = hl_code(code) + (f'<span class="tk-c">{html.escape(com, quote=False)}</span>' if com else "")
            cls = "row hl" if any(k in raw for k in mark) else "row"
            rows.append(f'<div class="{cls}"><span class="ln">{n}</span><span class="lc">{body}</span></div>')
    return "\n".join(rows)

def shell(command):
    return ('<div class="row tag"><span class="ln"></span><span class="lc">in a terminal</span></div>\n'
            f'<div class="row"><span class="ln">$</span><span class="lc">{html.escape(command)}</span></div>')

import json as _json

def json_html(value):
    """Pretty-prints JSON with two-space indents and colours each kind of token."""
    text = html.escape(_json.dumps(value, indent=2), quote=False)
    pattern = re.compile(r'(?P<key>"(?:\\.|[^"\\])*")(?=\s*:)|(?P<str>"(?:\\.|[^"\\])*")|(?P<lit>\b(?:true|false|null)\b)|(?P<num>-?\b\d+(?:\.\d+)?\b)')
    def paint(m):
        kind = "k" if m.group("key") else "s" if m.group("str") else "l" if m.group("lit") else "n"
        return f'<span class="j-{kind}">{m.group(0)}</span>'
    return pattern.sub(paint, text)

ASK_ID = "refund-1001-refund-investigator-1"
ENDPOINTS = [
    dict(verb="GET", path="/health", what="Is the agent ready to take work?",
         status="200 OK", response={"ready": True},
         note="The platform waits for this answer before it treats a newly woken agent as ready."),
    dict(verb="GET", path="/v1/info", what="Who is this agent, and how much has it done?",
         status="200 OK", response={"contract": "v1", "instance_id": "aa01a6851023", "asks_handled": 2},
         note="The identity is created the first time it is needed and never changes afterwards, including across a freeze. "
              "The deploy check uses it to confirm that two copies differ and that memory survives."),
    dict(verb="POST", path="/v1/asks", what="Here is a piece of work.", team=True,
         request={"id": ASK_ID, "input": {"task": "review", "order_id": "A-1002", "amount": 480, "reason": "it stopped working after two days"}},
         status="202 Accepted", response={"id": ASK_ID, "status": "running", "output": None, "error": "", "progress": None},
         note="The library answers at once and runs the function registered with <code>@agent.on_message</code> in the background, "
              "passing it <code>input</code>. There is one function per agent, so every piece of work goes to it. "
              "Sending the same <code>id</code> again returns the existing record with <code>200</code> and does not start the work a second time."),
    dict(verb="GET", path="/v1/asks/<id>", what="How is that piece of work going?",
         status="200 OK", response={"id": ASK_ID, "status": "done",
                                    "output": {"recommendation": "approve", "reasons": "Delivered 6 days ago and reported faulty."},
                                    "error": "", "progress": "investigating the request"},
         note="<code>status</code> is <code>running</code>, <code>done</code> or <code>failed</code>. <code>output</code> is whatever the team's function returned. "
              "If the function raised an error, <code>status</code> is <code>failed</code> and <code>error</code> says why. An unknown <code>id</code> gets <code>404</code>."),
]

def api_reference():
    cards = []
    for e in ENDPOINTS:
        team = e.get("team", False)
        request = (f'<div class="jbox"><div class="jhead"><span>Request body</span></div><pre>{json_html(e["request"])}</pre></div>'
                   if "request" in e else "")
        cards.append(f"""      <article class="apicard{' team' if team else ''}">
        <div class="ep-doc">
          <div class="ep-line"><span class="verb{' post' if e['verb'] == 'POST' else ''}">{e['verb']}</span><code>{html.escape(e['path'])}</code></div>
          <p class="ep-what">{e['what']}</p>
          <p class="ep-note">{e['note']}</p>
          <span class="ep-runs{' yes' if team else ''}">{"Runs the team's function" if team else "Answered by the library"}</span>
        </div>
        <div class="ep-io">
          {request}
          <div class="jbox"><div class="jhead"><span>Response</span><span class="ok">{e['status']}</span></div><pre>{json_html(e['response'])}</pre></div>
        </div>
      </article>""")
    return f"""    <details class="apifold">
      <summary>
        <span class="fold-title">The agent web API</span>
        <span class="fold-hint">Four addresses every agent inherits from the platform's library</span>
        <span class="fold-chips"><code>GET /health</code><code>GET /v1/info</code><code>POST /v1/asks</code><code>GET /v1/asks/&lt;id&gt;</code></span>
        <span class="fold-toggle" aria-hidden="true"></span>
      </summary>
      <div class="apidoc">
        <div class="apidoc-head">
          <p>An agent inherits these four addresses from the platform's library. The team does not write them. Three lines of the team's own code bring them in:</p>
          <ul class="inherit">
            <li><code>agent = Agent()</code><span>creates the object that carries the API.</span></li>
            <li><code>@agent.on_message</code><span>hands it the team's function.</span></li>
            <li><code>agent.serve()</code><span>starts a small web server inside the agent's own process, on port 80, which answers all four.</span></li>
          </ul>
          <p>The platform is the only caller. One of the four addresses runs the team's function; the library answers the other three alone.</p>
        </div>
{chr(10).join(cards)}
        <p class="apidoc-foot">A team working in another language, without the library, would serve these four addresses themselves.</p>
      </div>
    </details>
"""

A = "examples/refunds/agent/agent.py"; W = "examples/refunds/workflow/workflow.py"
K = "examples/refunds/workflow/worker.py"; C = "examples/refunds/agent/agent.conf"
L = "lifecycle-manager/app/lifecycle.py"; H = "sdk/platform_sdk/temporal/__init__.py"; G = "sdk/platform_agent/server.py"

team_agent = render(A, [(61, 88), (91, 119), (124, 125)], ["@agent.on_message", "InMemorySaver()", "added-by-the-platform", "agent.serve()"])
team_wf = render(W, [(60, 89)], ["agent(", ".ask("])
team_wire = "\n".join([
    render(K, [(17, 26)], ["platform_worker_options"], tag=True),
    render(C, [(2, 9)], python=False, tag=True),
    shell("scripts/deploy-agent.sh examples/refunds/agent"),
])
plat_life = render(L, [(82, 102), (108, 112), (137, 140)], ["execute_activity("])
plat_sdk = render(H, [(56, 72), (105, 116)], ["execute_activity(", "handle.release()"])
plat_agent = render(G, [(93, 105), (112, 123)], ["self._handler = fn", "if not self._instance_id", "if ask_id in self._asks"])

AGENT_GRAPH = """    <figure>
      <h3 class="fig-title">The agent loop</h3>
      <div class="plate">
        <svg viewBox="0 0 1240 372" role="img" aria-label="The example agent's reasoning loop. A message arrives and goes to a step named think, where the OpenAI model reads the conversation. The model either answers, and the answer goes back to the caller, or asks for a tool. The tools step runs look_up_order or refund_history and returns the result to think. Calls to the model leave through the platform's gateway, which adds the key. The conversation is kept in the agent's memory.">
          <defs>
            <marker id="ah4" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7.5" markerHeight="7.5" orient="auto-start-reverse"><path d="M0 0.6 L10 5 L0 9.4 z" class="d-head"/></marker>
          </defs>

          <!-- what stays in the agent's memory -->
          <rect x="470" y="124" width="300" height="218" rx="12" class="d-teambox"/>
          <text x="620" y="362" text-anchor="middle" class="d-p">The conversation so far stays in the agent's memory, so it survives a freeze.</text>

          <!-- the model, outside the platform -->
          <rect x="500" y="16" width="240" height="56" rx="8" class="d-ext"/>
          <text x="620" y="40" text-anchor="middle" class="d-h">OpenAI model</text>
          <text x="620" y="58" text-anchor="middle" class="d-p">outside the platform</text>
          <line x1="620" y1="72" x2="620" y2="140" class="d-arrow" marker-start="url(#ah4)" marker-end="url(#ah4)"/>
          <rect x="540" y="96" width="160" height="20" rx="10" class="d-pill"/>
          <text x="620" y="110" text-anchor="middle" class="d-m">gateway adds the key</text>

          <!-- in -->
          <rect x="130" y="146" width="220" height="52" rx="7" class="d-card"/>
          <text x="146" y="168" class="d-h">A message arrives</text>
          <text x="146" y="186" class="d-p">review, or write message</text>
          <line x1="350" y1="172" x2="499" y2="172" class="d-arrow" marker-end="url(#ah4)"/>
          <text x="410" y="164" text-anchor="middle" class="d-l">start</text>

          <!-- think -->
          <rect x="500" y="140" width="240" height="64" rx="8" class="d-own"/>
          <text x="620" y="167" text-anchor="middle" class="d-on-own">think</text>
          <text x="620" y="186" text-anchor="middle" class="d-on-own" style="font-weight:400">the model answers, or asks for a tool</text>

          <!-- tools -->
          <line x1="580" y1="204" x2="580" y2="261" class="d-arrow" marker-end="url(#ah4)"/>
          <text x="572" y="237" text-anchor="end" class="d-l">asks for a tool</text>
          <line x1="660" y1="262" x2="660" y2="205" class="d-arrow" marker-end="url(#ah4)"/>
          <text x="668" y="237" class="d-l">the result</text>
          <rect x="500" y="262" width="240" height="64" rx="8" class="d-own"/>
          <text x="620" y="289" text-anchor="middle" class="d-on-own">tools</text>
          <text x="620" y="308" text-anchor="middle" class="d-on-own" style="font:400 10.5px var(--f-mono)">look_up_order · refund_history</text>

          <!-- out -->
          <line x1="740" y1="172" x2="889" y2="172" class="d-arrow" marker-end="url(#ah4)"/>
          <text x="830" y="164" text-anchor="middle" class="d-l">answers</text>
          <rect x="890" y="146" width="220" height="52" rx="7" class="d-card"/>
          <text x="906" y="168" class="d-h">The answer goes back</text>
          <text x="906" y="186" class="d-p">a recommendation, or a message</text>
        </svg>
      </div>
      <figcaption><b>Figure 4.</b> The example agent's reasoning loop, built with LangGraph in <code>agent.py</code>. The model either answers or asks for a tool, and a tool's result goes back to the model. This shape is the team's choice. The platform sees only a message going in and an answer coming out.</figcaption>
    </figure>
"""

def card(cls, tag_cls, tag, title, path, notes, rows, label):
    lis = "\n".join(f"          <li>{n}</li>" for n in notes)
    return f'''    <article class="codecard {cls}">
      <div class="rail">
        <span class="own-tag {tag_cls}">{tag}</span>
        <h3>{title}</h3>
        <p class="path">{path.replace("/", "/<wbr>").replace("<wbr>>", ">")}</p>
        <ul>
{lis}
        </ul>
      </div>
      <div class="code" tabindex="0" role="region" aria-label="{label}"><div class="codeinner">
{rows}
      </div></div>
    </article>
'''

code_team = f'''  <!-- ============================ CODE: THE TEAM ============================ -->
  <section id="code">
    <div class="sec-head">
      <span class="kicker">Code · the team's side</span>
      <h2>What a team writes</h2>
      <p>An agent, a workflow, and a few lines to connect them. The excerpts below are the example team's own code. None of it wakes, freezes or removes an agent.</p>
    </div>

{api_reference()}
{AGENT_GRAPH}
{card("c-agent", "t-own", "Solution team", "The agent", A + "<br>lines 61–88, 91–119 and 124–125",
      ["A small LangGraph loop on an OpenAI model: think, use a tool, think again. The framework and the model are the team's choice.",
       "One function, registered with <code>@agent.on_message</code>, is given each message and returns an answer. The last line starts it.",
       "The conversation is kept in the process's memory. The second task sends no order details and still gets the right answer, even after a freeze.",
       "The API key in the code is a placeholder. The platform adds the real one to calls on their way to the model.",
       "They implement no web API. This team uses the platform's Python library, which answers the platform's calls and runs this function when work arrives. The reference above shows what it answers."],
      team_agent, "Excerpt from " + A)}
{card("c-agent", "t-own", "Solution team", "The business workflow", W + "<br>lines 60–89",
      ["The steps of a refund, in business terms, on the team's own engine.",
       "The marked lines are every contact with the platform: name an agent, ask it for work.",
       "The agent advises. Who must sign off, and paying the refund, stay in the workflow.",
       "Line 73 can wait for days. Nothing here tells anyone to free the agent meanwhile."],
      team_wf, "Excerpt from " + W)}
{card("c-agent", "t-own", "Solution team", "Connecting it", "worker.py, agent.conf, and one command",
      ["One marked line in their worker adds the platform's connector and the clean-up when a workflow ends.",
       "The settings name the agent, its team and its size, the one outside address it may call, and the secret the platform adds to those calls.",
       "One command builds the agent, deploys it, and runs the freeze test."],
      team_wire, "Excerpts from the team's worker and settings")}
  </section>
'''

code_platform = f'''  <!-- ============================ CODE: THE PLATFORM ============================ -->
  <section id="platform-code">
    <div class="sec-head">
      <span class="kicker">Code · the platform's side</span>
      <h2>What the platform does so they don't have to</h2>
      <p>Highlights from the three pieces behind a team's few lines: the lifecycle manager that decides when agents wake and sleep, the agent construct a workflow calls, and the agent adapter that fits a team's function to the platform. All excerpts are from the repository, unedited.</p>
    </div>

{card("c-wf", "t-wf", "Platform", "Agent lifecycle manager", L + "<br>lines 82–102, 108–112, 137–140",
      ["One of these runs for every agent. It is the only place that decides to wake or freeze.",
       "Awake, it waits for more work for the idle window, then freezes the agent. Frozen, it waits with nothing running.",
       "The marked lines are the runtime commands: create, suspend, resume, delete."],
      plat_life, "Excerpts from " + L)}
{card("c-wf", "t-wf", "Platform", "The agent construct", H + "<br>lines 56–72 and 105–116",
      ["What <code>agent(…).ask(…)</code> does inside a team's workflow.",
       "It gives each ask a unique ID and hands it to the lifecycle manager. It knows nothing about the runtime.",
       "The second part runs when any workflow ends and releases the agents it used, which is why teams never clean up."],
      plat_sdk, "Excerpts from " + H)}
{card("c-wf", "t-wf", "Platform", "The agent adapter", G + "<br>lines 93–105 and 112–123",
      ["The <code>Agent</code> class a team's function is registered on. It adapts that function to the platform by serving the four web addresses the platform calls, so a team using it does not implement them.",
       "Identity is created on first use, never at startup, because every agent is cloned from one started copy.",
       "A repeated ask with a known ID returns the existing one, so a retry anywhere above never runs the work twice."],
      plat_agent, "Excerpts from " + G)}
  </section>
'''



head = (HERE / "page_head.html").read_text().rstrip("\n")
body = (HERE / "page_body.html").read_text().replace("{{CODE_TEAM}}", code_team).replace("{{CODE_PLATFORM}}", code_platform)
fragment = head + "\n\n" + body
(HERE / "fragment.html").write_text(fragment)
(HERE / "index.html").write_text(
    '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    "<style>body{margin:0}</style>\n</head>\n<body>\n" + fragment + "</body>\n</html>\n")
print("built", HERE / "index.html")
