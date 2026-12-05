"""本机英语练习页。运行 python -m cidaren.practice_web 启动。"""

import ipaddress
import os
import re
import threading
from urllib.parse import urlsplit, urlunsplit

from flask import Flask, jsonify, render_template_string, request

from . import a
from .config import get_runtime_config, save_runtime_config


app = Flask(__name__, static_folder=None)
app.config.update(MAX_CONTENT_LENGTH=1024 * 1024, TRUSTED_HOSTS=["127.0.0.1", "localhost", "[::1]"])
config_lock = threading.Lock()


def public_settings():
    config = get_runtime_config()
    url = urlsplit(config["LLM_URL"].strip())
    # Omit URL credentials and query strings from the public status display.
    base_url = urlunsplit((url.scheme, url.netloc.rsplit("@", 1)[-1], url.path, "", ""))
    return {"model": config["LLM_MODEL"].strip() or "step-3.6", "base_url": base_url}


def parse_topic(data):
    if not isinstance(data, dict):
        raise ValueError("请使用 JSON 对象传入题目。")
    mode, stem, options = (data.get(key) for key in ("topic_mode", "stem", "options"))
    if type(mode) is not int or mode not in (0, 11, 31, 32):
        raise ValueError("请选择阅读与语法、语境词义、单词释义或按序组词。")
    if not isinstance(stem, dict):
        raise ValueError("请填写题干。")
    content = stem.get("content")
    if mode == 32 and type(content) is int:
        content = str(content)
    if not isinstance(content, str) or not content.strip():
        raise ValueError("请填写词数。" if mode == 32 else "请填写题干。")
    remark = stem.get("remark", "")
    if not isinstance(remark, str):
        raise ValueError("题目备注应为文本。")
    if not isinstance(options, list) or len(options) < (1 if mode == 32 else 2):
        raise ValueError("请至少提供一个候选词。" if mode == 32 else "请至少提供两个选项。")
    texts = []
    for option in options:
        value = option.get("content") if isinstance(option, dict) else None
        if not isinstance(value, str) or not value.strip():
            raise ValueError("每个选项都需要有文本内容。")
        texts.append(value.strip())

    count = None
    if mode == 32:
        content = content.strip()
        if re.fullmatch(r"[0-9]{1,6}", content):
            count = int(content)
        elif re.fullmatch(r"[_\s]+", content):
            blanks = content.split()
            count = len(blanks) if len(blanks) > 1 else content.count("_")
        if count is None or not 1 <= count <= len(texts):
            raise ValueError("词数须为正整数，且不能多于候选词数。")
        if not remark.strip():
            raise ValueError("请填写所组短语的中文含义。")
        if any(re.search("[,，]", word) for word in texts):
            raise ValueError("候选词中不能含有逗号。")
        content = str(count)
    topic = {
        "topic_mode": mode,
        "stem": {"content": content.strip(), "remark": remark.strip()},
        "options": [{"content": text} for text in texts],
    }
    return topic, texts, count


def resolve_phrase(raw, choices, count):
    parts = [part.strip() for part in re.split("[,，]", raw)]
    if len(parts) != count:
        raise ValueError("模型输出的词数与题目不符，请重新作答。")
    available = choices.copy()
    words = []
    for part in parts:
        match = part if part in available else next(
            (word for word in available if word.casefold() == part.casefold()), None
        )
        if match is None:
            raise ValueError("模型返回了候选词以外的内容，或重复使用了某个词。")
        words.append(match)
        available.remove(match)
    return words


def practice_format(topic, choices, count):
    stem = topic["stem"]
    candidates = {"type": "string", "enum": list(dict.fromkeys(choices))}
    if count is not None:
        key = "words"
        value = {"type": "array", "items": candidates, "minItems": count, "maxItems": count}
        instruction = "Translate the Chinese expression into idiomatic English. List its words in English reading order."
        question = f'Chinese expression: {stem["remark"]}\nLength: {count} words.'
    else:
        key, value = "answer", candidates
        instruction = {
            0: "Answer the reading or grammar question. Select the exact text of the best option.",
            11: "Choose the meaning of the word in braces in the context of the given sentence.",
            31: "Choose the correct definition of the given word.",
        }[topic["topic_mode"]]
        question = "\n".join(filter(None, [stem["content"], stem["remark"], "Options:", *choices]))
    schema = {"type": "object", "properties": {key: value}, "required": [key], "additionalProperties": False}
    return {
        "messages": [{"role": "system", "content": instruction}, {"role": "user", "content": question}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "practice_answer", "strict": True, "schema": schema}},
        "temperature": 0,
    }


@app.get("/")
def home():
    return render_template_string(PAGE, style=STYLE, **public_settings())


@app.get("/console")
def console():
    response = app.make_response(render_template_string(CONSOLE, style=STYLE, **public_settings()))
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    return response


def provider_origin(url):
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment or "\\" in url or "%" in parts.netloc
            or any(c.isspace() for c in url)):
        raise ValueError("请输入有效的 HTTP 或 HTTPS 接口地址，密钥请填写在 API 密钥栏。")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("接口端口应为 1 至 65535 之间的整数。") from None
    if port == 0:
        raise ValueError("接口端口应为 1 至 65535 之间的整数。")
    return parts.scheme, parts.hostname, port or (443 if parts.scheme == "https" else 80)


@app.post("/api/config")
def save_model_config():
    origin = request.headers.get("Origin")
    if not ipaddress.ip_address(request.remote_addr).is_loopback or origin != request.host_url.rstrip("/"):
        return jsonify(error="请从本机的模型配置页面保存设置。"), 403
    if not request.is_json:
        return jsonify(error="请使用 application/json 保存设置。"), 415
    data = request.get_json(silent=True)
    fields = {"LLM_URL", "LLM_MODEL", "LLM_KEY"}
    if not isinstance(data, dict) or set(data) != fields or not all(isinstance(v, str) for v in data.values()):
        return jsonify(error="请提交模型接口、模型名和密钥三个字段。"), 400
    settings = {name: value.strip() for name, value in data.items()}
    if not settings["LLM_MODEL"] or any(not v.isprintable() for v in settings.values() if v):
        return jsonify(error="请填写模型名，配置字段应为单行文本。"), 400
    try:
        new_origin = provider_origin(settings["LLM_URL"])
    except ValueError:
        return jsonify(error="接口地址无效，请填写完整的 HTTP 或 HTTPS 地址与有效端口，避免附加密钥、查询参数或片段。"), 400
    with config_lock:
        current = get_runtime_config()
        if not settings["LLM_KEY"]:
            try:
                previous_origin = provider_origin(current["LLM_URL"])
            except ValueError:
                previous_origin = None
            if new_origin != previous_origin:
                return jsonify(error="接口来源已更改，请填写新接口的密钥。"), 400
            settings["LLM_KEY"] = current["LLM_KEY"].strip()
            if not settings["LLM_KEY"]:
                return jsonify(error="请填写 API 密钥。本机 Ollama 直连接口可填 ollama。"), 400
        try:
            save_runtime_config(settings)
        except OSError:
            return jsonify(error="配置文件写入失败，请检查文件权限后重试。"), 500
        return jsonify(ok=True, **public_settings())


@app.get("/health")
def health():
    return jsonify(service="cidaren-practice", status="ok", **public_settings())


@app.errorhandler(413)
def too_large(_error):
    return jsonify(error="题目超过 1 MB，请缩短阅读材料后重试。"), 413


@app.post("/api/practice")
def practice():
    origin = request.headers.get("Origin")
    if origin is not None and origin != request.host_url.rstrip("/"):
        return jsonify(error="请从本机练习页面提交题目。"), 403
    if not request.is_json:
        return jsonify(error="请使用 application/json 提交题目。"), 415
    try:
        topic, choices, count = parse_topic(request.get_json(silent=True))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400

    config = get_runtime_config()
    if not config["LLM_URL"].strip() or not config["LLM_KEY"].strip():
        return jsonify(error="模型连接配置不完整，请检查 LLM_URL 和 LLM_KEY。"), 503
    local_format = practice_format(topic, choices, count) if config["LLM_MODEL"] in (
        "english-tutor:2b", "english-tutor:3b", "english-tutor:4b") else None
    raw = a._llm_answer(topic, {}, practice_format=local_format)
    if raw is None:
        return jsonify(error="未获得可解析的模型答案，请检查模型服务后重试。"), 502
    if count is not None:
        if not isinstance(raw, str):
            return jsonify(error="模型未按顺序返回所选词。"), 502
        try:
            words = resolve_phrase(raw, choices, count)
        except ValueError as exc:
            return jsonify(error=str(exc)), 502
        return jsonify(answer=" ".join(words), words=words)
    if type(raw) is not int or not 0 <= raw < len(choices):
        return jsonify(error="模型返回的选项编号超出了本题范围，请重新作答。"), 502
    return jsonify(answer=choices[raw], index=raw)


STYLE = '''
* {box-sizing:border-box}
body {margin:0;background:#f5f7fb;color:#1d2939;font:1rem/1.55 "Segoe UI","Microsoft YaHei",sans-serif}
main {width:min(100% - 32px,740px);margin:clamp(20px,5vw,56px) auto}
h1 {font-size:clamp(1.7rem,4vw,2.2rem);margin:0 0 .45rem}
.settings {margin:0 0 1.25rem;color:#526175;font-size:.88rem;overflow-wrap:anywhere}
.settings span {display:inline-block;margin-right:1.3rem}
a {color:#075cad}
form {background:white;border:1px solid #e1e7f0;border-radius:16px;padding:clamp(18px,4vw,30px);box-shadow:0 8px 24px #0f172a09}
fieldset {border:0;margin:0;padding:0;min-width:0}
.field {margin:0 0 1rem}
label {display:block;font-weight:600;margin:0 0 .35rem}
textarea,select,input,button {font:inherit}
textarea,select,input {width:100%;background:#fff;color:#18283a;border:1px solid #b7c3d1;border-radius:8px;padding:.63rem .8rem}
textarea {resize:vertical;display:block;line-height:1.5}
select {appearance:none;padding-right:2.4rem}
.select-wrap {position:relative}
.select-wrap::after {content:"";pointer-events:none;position:absolute;right:1rem;top:44%;width:.43rem;height:.43rem;border:solid #425368;border-width:0 1.5px 1.5px 0;transform:rotate(45deg)}
button {border:0;border-radius:8px;color:white;background:#0767c8;font-weight:600;padding:.65rem 1.25rem;cursor:pointer}
button:hover {background:#0857a7} button:disabled {opacity:.6;cursor:wait}
:focus-visible {outline:3px solid #4098f0;outline-offset:2px}
.result {margin:.95rem 0 0;padding:.8rem 1rem;border-radius:8px;background:#eff6ff;white-space:pre-wrap;overflow-wrap:anywhere}
.result:empty {display:none} .error {background:#fff2ed;color:#8e3325}
'''

PAGE = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>英语练习 · 词达人</title><style>{{ style|safe }}</style></head>
<body><main>
<h1>英语练习</h1>
<p class="settings"><span>模型 {{ model }}</span><span>接口 {{ base_url }}</span><a href="/console">模型配置</a></p>
<form id="practice"><fieldset id="fields">
<div class="field"><label for="mode">题型</label><div class="select-wrap"><select id="mode">
<option value="0">阅读与语法选择题</option><option value="11">语境词义</option><option value="31">单词释义</option><option value="32">按序组词</option>
</select></div></div>
<div class="field" id="stem-field"><label for="stem" id="stem-label">题干</label>
<textarea id="stem" rows="4" required placeholder="粘贴阅读材料和问题，或输入语法题。"></textarea></div>
<div class="field" id="count-field" hidden><label for="count">短语词数</label><input type="number" id="count" min="1" step="1" value="2"></div>
<div class="field" id="remark-field" hidden><label id="remark-label" for="remark">中文含义</label><input id="remark"></div>
<div class="field"><label for="choices" id="choices-label">选项（每行一项）</label><textarea id="choices" required rows="4" placeholder="直接填写选项内容，无需编号。"></textarea></div>
<button type="submit" id="submit">查看模型答案</button></fieldset>
<p class="result" id="result" role="status" aria-live="polite"></p></form>
</main><script>
const byId = id => document.getElementById(id);
const form = byId('practice'), mode = byId('mode'), result = byId('result');
function setMode() {
  const phrase = mode.value === '32', context = mode.value === '11';
  byId('stem-field').hidden = phrase;
  byId('stem').required = !phrase;
  byId('stem-label').textContent = context ? '句子（用 {} 标出目标词）' : mode.value === '31' ? '单词' : '题干';
  byId('stem').placeholder = context ? 'The boat reached the {bank}.' : mode.value === '31' ? '例如 frequent' : '粘贴阅读材料和问题，或输入语法题。';
  byId('count-field').hidden = !phrase;
  byId('count').disabled = !phrase;
  byId('count').required = phrase;
  byId('remark-field').hidden = !(phrase || context);
  byId('remark').required = phrase;
  byId('remark-label').textContent = phrase ? '短语的中文含义' : '句子的中文翻译（选填）';
  byId('choices-label').textContent = phrase ? '候选词（每行一个）' : '选项（每行一项）';
}
mode.addEventListener('change', setMode);
form.addEventListener('input', () => { result.textContent = ''; });
form.addEventListener('submit', async event => {
  event.preventDefault();
  const type = Number(mode.value);
  const topic = {topic_mode:type, stem:{content:type === 32 ? byId('count').value : byId('stem').value,
    remark:type === 32 || type === 11 ? byId('remark').value : ''},
    options:byId('choices').value.split(/\r?\n/).map(x => x.trim()).filter(Boolean).map(content => ({content}))};
  byId('fields').disabled = true;
  result.classList.remove('error');
  result.textContent = '模型正在作答…';
  try {
    const response = await fetch('/api/practice', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(topic)});
    const reply = await response.json();
    if (!response.ok) throw new Error(reply.error || '请求失败，请重试。');
    result.textContent = Array.isArray(reply.words) ? '模型答案　' + reply.answer : '模型答案　第 ' + (reply.index + 1) + ' 项　' + reply.answer;
  } catch (error) {
    result.classList.add('error');
    result.textContent = error.message;
  } finally {
    byId('fields').disabled = false;
  }
});
setMode();
</script></body></html>'''


CONSOLE = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>模型配置 · 词达人</title><style>{{ style|safe }}</style></head>
<body><main><h1>模型配置</h1><p class="settings"><a href="/">返回英语练习</a></p>
<form id="config"><fieldset>
<div class="field"><label for="LLM_URL">模型接口（LLM_URL）</label>
<input id="LLM_URL" name="LLM_URL" type="url" value="{{ base_url }}" required spellcheck="false"></div>
<div class="field"><label for="LLM_MODEL">模型名（LLM_MODEL）</label>
<input id="LLM_MODEL" name="LLM_MODEL" value="{{ model }}" required spellcheck="false"></div>
<div class="field"><label for="LLM_KEY">API 密钥（LLM_KEY）</label>
<input id="LLM_KEY" name="LLM_KEY" type="password" autocomplete="new-password" aria-describedby="key-hint">
<small id="key-hint">留空可保留当前密钥。切换接口来源时，请填写对应的密钥。</small></div>
<button type="submit">保存配置</button></fieldset>
<p id="feedback" class="result" role="status" aria-live="polite"></p></form></main>
<script>
const form = document.getElementById('config');
const fields = form.querySelector('fieldset'), feedback = document.getElementById('feedback');
form.addEventListener('input', () => { feedback.textContent = ''; });
form.addEventListener('submit', async event => {
  event.preventDefault();
  const settings = Object.fromEntries(new FormData(form));
  fields.disabled = true;
  feedback.classList.remove('error');
  feedback.textContent = '正在保存…';
  try {
    const response = await fetch('/api/config', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(settings)});
    const reply = await response.json();
    if (!response.ok) throw new Error(reply.error || '配置保存失败。');
    document.getElementById('LLM_KEY').value = '';
    feedback.textContent = '已保存，下次练习会使用此配置。';
  } catch (error) {
    feedback.classList.add('error');
    feedback.textContent = error.message;
  } finally {
    fields.disabled = false;
  }
});
</script></body></html>'''


def main():
    app.run(host="127.0.0.1", port=int(os.getenv("CIDAREN_PRACTICE_PORT", "5000")), debug=False)


if __name__ == "__main__":
    main()
