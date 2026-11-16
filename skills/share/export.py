#!/usr/bin/env python3
"""Convert an AI agent JSONL session transcript to styled HTML."""

import json
import sys
import re
import html
import os
from datetime import datetime


def strip_system_tags(text):
    """Remove system-reminder, local-command-caveat, and other internal tags."""
    text = re.sub(r'<system-reminder>.*?</system-reminder>', '', text, flags=re.DOTALL)
    text = re.sub(r'<local-command-caveat>.*?</local-command-caveat>', '', text, flags=re.DOTALL)
    text = re.sub(r'<available-deferred-tools>.*?</available-deferred-tools>', '', text, flags=re.DOTALL)
    text = re.sub(r'<command-name>.*?</command-name>', '', text, flags=re.DOTALL)
    text = re.sub(r'<command-message>.*?</command-message>', '', text, flags=re.DOTALL)
    text = re.sub(r'<command-args>.*?</command-args>', '', text, flags=re.DOTALL)
    text = re.sub(r'<local-command-stdout>.*?</local-command-stdout>', '', text, flags=re.DOTALL)
    text = re.sub(r'<task-notification>.*?</task-notification>', '', text, flags=re.DOTALL)
    text = re.sub(r'<canceled>.*?</canceled>', '', text, flags=re.DOTALL)
    text = re.sub(r'<functions>.*?</functions>', '', text, flags=re.DOTALL)
    text = re.sub(r'<bash-input>(.*?)</bash-input>', r'`\1`', text, flags=re.DOTALL)
    text = re.sub(r'<bash-stdout>.*?</bash-stdout>', '', text, flags=re.DOTALL)
    text = re.sub(r'<bash-stderr>.*?</bash-stderr>', '', text, flags=re.DOTALL)
    return text.strip()


def inline_format(text):
    """Handle inline markdown formatting."""
    text = html.escape(text)
    text = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', text)
    text = re.sub(r'\*(.+?)\*', r'<em>\1</em>', text)
    text = re.sub(r'`(.+?)`', r'<code class="inline-code">\1</code>', text)
    text = re.sub(r'\[(.+?)\]\((.+?)\)', r'<a href="\2">\1</a>', text)
    return text


def md_to_html(text):
    """Simple markdown to HTML conversion."""
    text = strip_system_tags(text)
    if not text:
        return ''

    lines = text.split('\n')
    result = []
    in_code_block = False
    code_lang = ''
    code_lines = []
    in_list = False
    list_type = None
    in_table = False

    def close_list():
        nonlocal in_list, list_type
        if in_list:
            result.append(f'</{list_type}>')
            in_list = False
            list_type = None

    def close_table():
        nonlocal in_table
        if in_table:
            result.append('</tbody></table>')
            in_table = False

    def render_code_block():
        lang_label = f'<span class="code-lang">{html.escape(code_lang)}</span>' if code_lang else ''
        raw = '\n'.join(code_lines)
        data = html.escape(raw, quote=True)
        copy_btn = f'<button class="copy-btn code-copy-btn" data-code="{data}" onclick="copyCode(this)">Copy</button>'
        if code_lang == 'diff':
            diff_lines = []
            for cl in code_lines:
                escaped = html.escape(cl)
                if cl.startswith('+'):
                    diff_lines.append(f'<span class="diff-add">{escaped}</span>')
                elif cl.startswith('-'):
                    diff_lines.append(f'<span class="diff-del">{escaped}</span>')
                elif cl.startswith('@@'):
                    diff_lines.append(f'<span class="diff-hunk">{escaped}</span>')
                else:
                    diff_lines.append(escaped)
            return f'<div class="code-block-wrap">{lang_label}{copy_btn}<pre class="code-block diff"><code>{chr(10).join(diff_lines)}</code></pre></div>'
        code_content = html.escape(raw)
        return f'<div class="code-block-wrap">{lang_label}{copy_btn}<pre class="code-block"><code>{code_content}</code></pre></div>'

    for line in lines:
        if in_code_block:
            if line.startswith('```'):
                result.append(render_code_block())
                in_code_block = False
                code_lines = []
                code_lang = ''
            else:
                code_lines.append(line)
            continue

        if line.startswith('```'):
            close_list()
            in_code_block = True
            code_lang = line[3:].strip()
            continue

        heading_match = re.match(r'^(#{1,6})\s+(.*)', line)
        if heading_match:
            close_list()
            level = len(heading_match.group(1))
            content = inline_format(heading_match.group(2))
            result.append(f'<h{level}>{content}</h{level}>')
            continue

        ul_match = re.match(r'^(\s*)[*\-+]\s+(.*)', line)
        if ul_match:
            content = inline_format(ul_match.group(2))
            if not in_list or list_type != 'ul':
                close_list()
                result.append('<ul>')
                in_list = True
                list_type = 'ul'
            result.append(f'<li>{content}</li>')
            continue

        ol_match = re.match(r'^(\s*)\d+\.\s+(.*)', line)
        if ol_match:
            content = inline_format(ol_match.group(2))
            if not in_list or list_type != 'ol':
                close_list()
                result.append('<ol>')
                in_list = True
                list_type = 'ol'
            result.append(f'<li>{content}</li>')
            continue

        # Table rows: lines starting and ending with |
        if re.match(r'^\|.*\|$', line.strip()):
            # Skip separator rows like |---|---|
            if re.match(r'^\|[\s\-:|]+\|$', line.strip()):
                continue
            cells = [c.strip() for c in line.strip().strip('|').split('|')]
            if not in_table:
                close_list()
                in_table = True
                header_cells = ''.join(f'<th>{inline_format(c)}</th>' for c in cells)
                result.append(f'<table><thead><tr>{header_cells}</tr></thead><tbody>')
            else:
                row_cells = ''.join(f'<td>{inline_format(c)}</td>' for c in cells)
                result.append(f'<tr>{row_cells}</tr>')
            continue

        close_table()

        if not line.strip():
            close_list()
            result.append('<br>')
            continue

        close_list()
        result.append(f'<p>{inline_format(line)}</p>')

    if in_code_block:
        result.append(render_code_block())
    close_table()
    close_list()

    return '\n'.join(result)


# A /share run writes its own URL into the conversation, so a later export of
# the same thread would republish the earlier page's supposedly unguessable
# path. Three defenses: truncate at the invocation that is running now, omit
# the steps of any earlier run, and redact export ids wherever they survive.
SHARE_COMMAND_RE = re.compile(r'<command-name>\s*/?share\s*</command-name>')
EXPORT_ID_RE = re.compile(r'exports/([a-z0-9]{8})\b')

SHARE_NOTE = ('An earlier `/share` export ran at this point. Its steps are '
              'omitted here, because they contain that export\'s URL.')


def is_share_invocation(entry):
    """True if this entry is the user invoking the /share skill."""
    if entry.get('type') != 'user':
        return False
    content = entry.get('message', {}).get('content', '')
    return isinstance(content, str) and bool(SHARE_COMMAND_RE.search(content))


def is_typed_user_entry(entry):
    """True for a message the user typed; tool results carry list content."""
    if entry.get('type') != 'user':
        return False
    return isinstance(entry.get('message', {}).get('content', ''), str)


def redact_export_ids(raw, ids):
    """Blank previously published export ids throughout the raw transcript.

    Applied to the JSONL text rather than to parsed values so that message
    prose, tool inputs and anything nested inside them are all covered by one
    pass. Substituting a same-shape token keeps every JSON string valid.
    """
    for export_id in ids:
        raw = re.sub(r'\b%s\b' % re.escape(export_id), 'REDACTED', raw)
    return raw


def plan_share_spans(entries):
    """Decide which entries to drop for the current and earlier /share runs.

    Returns (keep_count, censored, note_at). The current invocation and
    everything after it is cut by keep_count -- the page cannot name a URL
    that does not exist yet. Each earlier run becomes a single note, spanning
    from its command up to the next message the user typed.
    """
    share_idx = [i for i, e in enumerate(entries) if is_share_invocation(e)]
    keep_count = len(entries)
    if share_idx:
        keep_count = share_idx[-1]
        share_idx = share_idx[:-1]

    censored, note_at = set(), {}
    for i in share_idx:
        if i >= keep_count:
            continue
        j = i + 1
        while j < keep_count and not is_typed_user_entry(entries[j]):
            j += 1
        note_at[i] = SHARE_NOTE
        censored.update(range(i, j))
    return keep_count, censored, note_at


def parse_jsonl(filepath, stats=None):
    """Parse JSONL and extract conversation messages."""
    # First pass: collect AskUserQuestion answers keyed by tool_use_id
    answers_by_id = {}
    entries = []
    with open(filepath, 'r') as f:
        raw = f.read()
    export_ids = sorted(set(EXPORT_ID_RE.findall(raw)))
    if export_ids:
        raw = redact_export_ids(raw, export_ids)
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        entries.append(entry)
        if entry.get('type') == 'user':
            tool_result = entry.get('toolUseResult', {})
            if isinstance(tool_result, dict) and 'answers' in tool_result:
                content = entry.get('message', {}).get('content', [])
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get('type') == 'tool_result':
                            answers_by_id[block.get('tool_use_id')] = tool_result['answers']

    keep_count, censored, note_at = plan_share_spans(entries)
    if stats is not None:
        stats['truncated'] = len(entries) - keep_count
        stats['censored'] = len(censored)
        stats['earlier_runs'] = len(note_at)
        stats['export_ids'] = export_ids

    # Second pass: build messages
    messages = []
    for entry_idx, entry in enumerate(entries[:keep_count]):
        if entry_idx in note_at:
            messages.append({'role': 'note', 'text': note_at[entry_idx],
                             'timestamp': entry.get('timestamp')})
        if entry_idx in censored:
            continue
        msg_type = entry.get('type')
        if msg_type == 'attachment':
            # A message typed while the turn was running is delivered as a
            # queued command, never as a user entry -- without this it is
            # missing from the page entirely. Every other attachment type is
            # a harness reminder nobody typed.
            att = entry.get('attachment') or {}
            if (att.get('type') == 'queued_command'
                    and (att.get('origin') or {}).get('kind') == 'human'):
                text = strip_system_tags(att.get('prompt', ''))
                if text:
                    messages.append({'role': 'user', 'text': text,
                                     'timestamp': att.get('timestamp') or entry.get('timestamp')})
            continue
        if msg_type == 'user':
            # Skill bodies and tool-triggered notices are recorded with role
            # "user" even though the user never wrote them; isMeta is the
            # harness's own flag for injected text, so it is what to trust.
            if entry.get('isMeta'):
                if stats is not None:
                    stats['injected'] = stats.get('injected', 0) + 1
                continue

            # Skip tool_result-only messages (answers rendered on assistant side)
            tool_result = entry.get('toolUseResult', {})
            if isinstance(tool_result, dict) and 'answers' in tool_result:
                continue

            content = entry.get('message', {}).get('content', '')
            if isinstance(content, str):
                text = strip_system_tags(content)
                if text:
                    messages.append({'role': 'user', 'text': text,
                                     'timestamp': entry.get('timestamp')})
            elif isinstance(content, list):
                texts = []
                for block in content:
                    if isinstance(block, dict) and block.get('type') == 'text':
                        t = strip_system_tags(block.get('text', ''))
                        if t:
                            texts.append(t)
                    elif isinstance(block, str):
                        t = strip_system_tags(block)
                        if t:
                            texts.append(t)
                if texts:
                    messages.append({'role': 'user', 'text': '\n'.join(texts),
                                     'timestamp': entry.get('timestamp')})

        elif msg_type == 'assistant':
            content = entry.get('message', {}).get('content', [])
            parts = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get('type')
                if btype == 'text':
                    text = strip_system_tags(block.get('text', ''))
                    if text:
                        parts.append({'type': 'text', 'content': text})
                elif btype == 'tool_use':
                    tool_id = block.get('id', '')
                    name = block.get('name', 'unknown')
                    inp = block.get('input', {})
                    if name == 'AskUserQuestion' and tool_id in answers_by_id:
                        parts.append({
                            'type': 'ask_user',
                            'input': inp,
                            'answers': answers_by_id[tool_id]
                        })
                    else:
                        parts.append({
                            'type': 'tool_use',
                            'name': name,
                            'input': inp
                        })
            if parts:
                messages.append({'role': 'assistant', 'parts': parts,
                                 'timestamp': entry.get('timestamp')})

    return messages


# Patterns for material that must not be published by accident. The export
# renders tool *inputs* verbatim -- bash commands, written file contents, edit
# diffs -- so anything secret that passed through them ships with the page.
SECRET_PATTERNS = [
    ('aws-access-key', r'(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Z])'),
    ('github-token', r'gh[pousr]_[A-Za-z0-9]{36,}'),
    ('github-pat', r'github_pat_[A-Za-z0-9_]{22,}'),
    ('anthropic-key', r'sk-ant-[A-Za-z0-9_\-]{20,}'),
    ('openai-style-key', r'(?<![A-Za-z0-9])sk-[A-Za-z0-9]{32,}'),
    ('slack-token', r'xox[abprs]-[A-Za-z0-9-]{10,}'),
    ('google-api-key', r'AIza[0-9A-Za-z_\-]{35}'),
    ('private-key-block', r'-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----'),
    ('jwt', r'eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}'),
    ('url-basic-auth', r'https?://[^/\s:@]+:[^/\s:@]{3,}@'),
    # Backticks excluded so prose about `-u user:pass` is not a finding.
    ('cli-basic-auth', r'(?:^|\s)-u\s+[^\s:`]{2,}:([^\s`]{6,})'),
    # No leading \b on the keyword: the common shapes are prefixed env vars
    # (DB_PASSWORD, GITHUB_TOKEN), and \b never matches after an underscore.
    ('secret-assignment',
     r'(?i)(?:password|passwd|secret|token|api[_-]?key|'
     r'access[_-]?key|auth[_-]?token|client[_-]?secret)\b\s*[=:]\s*'
     r'["\']?([^\s"\'#,}]{8,})'),
]

# Obvious non-secrets that the assignment pattern would otherwise flag.
PLACEHOLDER_HINTS = ('<', '$', '{{', '***', 'xxx', 'changeme', 'example',
                     'your-', 'yourkey', 'redacted', 'placeholder', 'dummy',
                     'fake', 'none', 'null', 'true', 'false')


def redact(value):
    value = value.strip()
    if len(value) <= 8:
        return '*' * len(value)
    return f'{value[:4]}{"*" * 6}{value[-2:]}'


def looks_like_placeholder(value):
    low = value.strip().strip('\'"').lower()
    return any(h in low for h in PLACEHOLDER_HINTS)


def scan_text(text, where, findings):
    for kind, pattern in SECRET_PATTERNS:
        for match in re.finditer(pattern, text):
            hit = match.group(match.lastindex or 0)
            if kind == 'secret-assignment' and looks_like_placeholder(hit):
                continue
            findings.append((where, kind, redact(hit)))


def flatten_values(value):
    """Every string inside a tool input, as separate lines.

    Scanning json.dumps() of the input instead would glue a file's lines
    together through escaped newlines, letting one placeholder on a later
    line suppress a real secret on an earlier one.
    """
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [t for v in value.values() for t in flatten_values(v)]
    if isinstance(value, (list, tuple)):
        return [t for v in value for t in flatten_values(v)]
    return [str(value)]


def scan_messages(messages):
    """Find likely secrets in everything the HTML page would render."""
    findings = []
    for idx, msg in enumerate(messages):
        label = f'msg {idx} ({msg["role"]})'
        if msg['role'] in ('user', 'note'):
            scan_text(msg['text'], label, findings)
            continue
        for part in msg.get('parts', []):
            if part['type'] == 'text':
                scan_text(part['content'], label, findings)
            elif part['type'] == 'tool_use':
                scan_text('\n'.join(flatten_values(part['input'])),
                          f'{label} {part["name"]}', findings)
            elif part['type'] == 'ask_user':
                scan_text('\n'.join(flatten_values(part['input'])),
                          label, findings)
    # Collapse duplicates while keeping first-seen order.
    seen, unique = set(), []
    for item in findings:
        if item in seen:
            continue
        seen.add(item)
        unique.append(item)
    return unique


def tool_summary(icon, body, detail=''):
    """One-line tool card, optionally expandable to a block of detail text."""
    summary = (f'<span class="tool-write-summary">'
               f'<span class="tool-write-icon">{icon}</span> {body}</span>')
    if not detail or not detail.strip():
        return f'<div class="tool-use tool-write">{summary}</div>'
    return (f'<details class="tool-use tool-write">\n'
            f'  <summary class="tool-bash-preview">{summary}</summary>\n'
            f'  <pre class="tool-input"><code>{html.escape(detail.strip())}</code></pre>\n'
            f'</details>')


def generate_html(messages, project_dir, title='Conversation'):
    """Generate styled HTML from messages."""
    now = datetime.now().strftime('%Y-%m-%d %H:%M')
    today = datetime.now().strftime('%Y-%m-%d')

    msg_html = []
    msg_idx = 0
    for msg in messages:
        if msg['role'] == 'user':
            content = md_to_html(msg['text'])
            msg_html.append(f'''<div class="message user-message" id="msg-{msg_idx}">
  <a class="message-label user-label" href="#msg-{msg_idx}" onclick="updateHash(this)">User</a>
  <div class="message-content">{content}</div>
</div>''')
            msg_idx += 1
        elif msg['role'] == 'note':
            content = md_to_html(msg['text'])
            msg_html.append(f'''<div class="message note-message" id="msg-{msg_idx}">
  <a class="message-label note-label" href="#msg-{msg_idx}" onclick="updateHash(this)">Omitted</a>
  <div class="message-content">{content}</div>
</div>''')
            msg_idx += 1
        elif msg['role'] == 'assistant':
            parts_html = []
            for part in msg['parts']:
                if part['type'] == 'text':
                    parts_html.append(md_to_html(part['content']))
                elif part['type'] == 'ask_user':
                    inp = part['input']
                    answers = part['answers']
                    questions = inp.get('questions', [])
                    for q in questions:
                        question_text = html.escape(q.get('question', ''))
                        header = html.escape(q.get('header', ''))
                        options = q.get('options', [])
                        selected = answers.get(q.get('question', ''), '')
                        options_html = []
                        for opt in options:
                            label = opt.get('label', '')
                            desc = opt.get('description', '')
                            is_selected = (label == selected)
                            sel_class = ' ask-option-selected' if is_selected else ''
                            radio = '&#9679;' if is_selected else '&#9675;'
                            radio_class = ' ask-radio-selected' if is_selected else ''
                            options_html.append(
                                f'<div class="ask-option{sel_class}">'
                                f'<span class="ask-radio{radio_class}">{radio}</span>'
                                f'<span class="ask-option-label">{html.escape(label)}</span>'
                                f'<span class="ask-option-desc">{html.escape(desc)}</span>'
                                f'</div>'
                            )
                        parts_html.append(
                            f'<div class="ask-question">'
                            f'<div class="ask-header">{header}</div>'
                            f'<div class="ask-text">{question_text}</div>'
                            f'<div class="ask-options">{"".join(options_html)}</div>'
                            f'</div>'
                        )
                elif part['type'] == 'tool_use':
                    tool_name = html.escape(part['name'])
                    tool_input = part['input']
                    # Bash tools: show the command as shell code
                    if part['name'] in ('Bash', 'Monitor') and isinstance(tool_input, dict) and 'command' in tool_input:
                        cmd = tool_input['command']
                        cmd_lines = cmd.split('\n')
                        cmd_escaped = html.escape(cmd)
                        # Encode for data attribute (double-escape quotes)
                        cmd_data = html.escape(cmd, quote=True)
                        copy_btn = f'<button class="copy-btn" data-code="{cmd_data}" onclick="copyCode(this)">Copy</button>'
                        if len(cmd_lines) <= 20:
                            parts_html.append(f'''<div class="tool-use tool-bash">
  <div class="tool-bash-header"><span class="tool-bash-label">&#128187; {tool_name}</span>{copy_btn}</div>
  <pre class="tool-input"><code>{cmd_escaped}</code></pre>
</div>''')
                        else:
                            preview = html.escape('\n'.join(cmd_lines[:19]))
                            fade_line = html.escape(cmd_lines[19])
                            parts_html.append(f'''<details class="tool-use tool-bash">
  <summary class="tool-bash-preview">
    <span class="tool-bash-header"><span class="tool-bash-label">&#128187; {tool_name}</span>{copy_btn}</span>
    <pre class="tool-input tool-preview-code"><code>{preview}\n<span class="fade-line">{fade_line}</span></code></pre>
  </summary>
  <pre class="tool-input"><code>{cmd_escaped}</code></pre>
</details>''')
                    elif part['name'] == 'Read' and isinstance(tool_input, dict) and 'file_path' in tool_input:
                        file_path = html.escape(tool_input['file_path'])
                        parts_html.append(f'''<div class="tool-use tool-write">
  <div class="tool-write-summary"><span class="tool-write-icon">&#128065;</span> <span class="tool-write-path">{file_path}</span></div>
</div>''')
                    elif part['name'] == 'Grep' and isinstance(tool_input, dict) and 'pattern' in tool_input:
                        pattern = html.escape(tool_input['pattern'])
                        path = html.escape(tool_input.get('path', ''))
                        path_suffix = f' in <span class="tool-write-path">{path}</span>' if path else ''
                        parts_html.append(f'''<div class="tool-use tool-write">
  <div class="tool-write-summary"><span class="tool-write-icon">&#128270;</span> <code class="inline-code">{pattern}</code>{path_suffix}</div>
</div>''')
                    elif part['name'] == 'Glob' and isinstance(tool_input, dict) and 'pattern' in tool_input:
                        pattern = html.escape(tool_input['pattern'])
                        parts_html.append(f'''<div class="tool-use tool-write">
  <div class="tool-write-summary"><span class="tool-write-icon">&#128270;</span> <code class="inline-code">{pattern}</code></div>
</div>''')
                    elif part['name'] == 'Write' and isinstance(tool_input, dict) and 'file_path' in tool_input:
                        file_path = html.escape(tool_input['file_path'])
                        raw = tool_input.get('content', '')
                        file_content = html.escape(raw)
                        lines = raw.split('\n')
                        if len(lines) <= 20:
                            preview_code = f'<pre class="tool-input"><code>{file_content}</code></pre>'
                            parts_html.append(f'''<div class="tool-use tool-write">
  <div class="tool-write-summary"><span class="tool-write-icon">&#128196;</span> <span class="tool-write-path">{file_path}</span></div>
  {preview_code}
</div>''')
                        else:
                            preview = html.escape('\n'.join(lines[:19]))
                            fade_line = html.escape(lines[19])
                            parts_html.append(f'''<details class="tool-use tool-write">
  <summary class="tool-bash-preview">
    <span class="tool-write-summary"><span class="tool-write-icon">&#128196;</span> <span class="tool-write-path">{file_path}</span></span>
    <pre class="tool-input tool-preview-code"><code>{preview}\n<span class="fade-line">{fade_line}</span></code></pre>
  </summary>
  <pre class="tool-input"><code>{file_content}</code></pre>
</details>''')
                    elif part['name'] == 'Edit' and isinstance(tool_input, dict) and 'file_path' in tool_input:
                        file_path = html.escape(tool_input['file_path'])
                        old_raw = tool_input.get('old_string', '')
                        new_raw = tool_input.get('new_string', '')
                        # Build per-line diff for both preview and full content
                        old_lines = old_raw.split('\n')
                        new_lines = new_raw.split('\n')
                        all_parts = []
                        for ol in old_lines:
                            all_parts.append(('del', ol))
                        for nl in new_lines:
                            all_parts.append(('add', nl))
                        all_lines_html = []
                        for kind, line in all_parts:
                            cls = 'diff-del' if kind == 'del' else 'diff-add'
                            all_lines_html.append(f'<span class="{cls}">{html.escape(line)}</span>')
                        full_content = ''.join(all_lines_html)
                        total = len(all_parts)
                        if total <= 20:
                            preview_lines = []
                            for kind, line in all_parts:
                                cls = 'diff-del' if kind == 'del' else 'diff-add'
                                preview_lines.append(f'<span class="{cls}">{html.escape(line)}</span>')
                            preview_code = f'<pre class="tool-input"><code>{"".join(preview_lines)}</code></pre>'
                            parts_html.append(f'''<div class="tool-use tool-write">
  <div class="tool-write-summary"><span class="tool-write-icon">&#9998;</span> <span class="tool-write-path">{file_path}</span></div>
  {preview_code}
</div>''')
                        else:
                            preview_lines = []
                            for kind, line in all_parts[:19]:
                                cls = 'diff-del' if kind == 'del' else 'diff-add'
                                preview_lines.append(f'<span class="{cls}">{html.escape(line)}</span>')
                            fade_kind, fade_text = all_parts[19]
                            fade_cls = 'diff-del' if fade_kind == 'del' else 'diff-add'
                            preview_lines.append(f'<span class="{fade_cls} fade-line">{html.escape(fade_text)}</span>')
                            preview_code = f'<pre class="tool-input tool-preview-code"><code>{"".join(preview_lines)}</code></pre>'
                            parts_html.append(f'''<details class="tool-use tool-write">
  <summary class="tool-bash-preview">
    <span class="tool-write-summary"><span class="tool-write-icon">&#9998;</span> <span class="tool-write-path">{file_path}</span></span>
    {preview_code}
  </summary>
  <pre class="tool-input"><code>{full_content}</code></pre>
</details>''')
                    elif part['name'] == 'Skill' and isinstance(tool_input, dict) and 'skill' in tool_input:
                        skill = html.escape(tool_input['skill'])
                        skill_args = html.escape(tool_input.get('args', '') or '')
                        parts_html.append(tool_summary(
                            '&#129513;',
                            f'<code class="inline-code">/{skill}</code>',
                            detail=skill_args))
                    elif part['name'] == 'Agent' and isinstance(tool_input, dict):
                        agent_type = html.escape(tool_input.get('subagent_type', 'agent'))
                        desc = html.escape(tool_input.get('description', ''))
                        parts_html.append(tool_summary(
                            '&#129302;',
                            f'<span class="tool-write-path">{agent_type}</span>'
                            + (f' &mdash; {desc}' if desc else ''),
                            detail=tool_input.get('prompt', '')))
                    elif part['name'] == 'TaskCreate' and isinstance(tool_input, dict):
                        subject = html.escape(tool_input.get('subject', ''))
                        parts_html.append(tool_summary(
                            '&#128203;', f'new task: {subject}',
                            detail=tool_input.get('description', '')))
                    elif part['name'] == 'TaskUpdate' and isinstance(tool_input, dict):
                        task_id = html.escape(str(tool_input.get('taskId', '')))
                        bits = [f'{html.escape(k)}: {html.escape(str(v))}'
                                for k, v in tool_input.items() if k != 'taskId']
                        detail_line = ', '.join(bits)
                        parts_html.append(tool_summary(
                            '&#9998;', f'task {task_id} &rarr; {detail_line}'))
                    elif part['name'] == 'ToolSearch' and isinstance(tool_input, dict):
                        query = html.escape(tool_input.get('query', ''))
                        parts_html.append(tool_summary(
                            '&#128270;',
                            f'tool search <code class="inline-code">{query}</code>'))
                    elif part['name'] == 'WebSearch' and isinstance(tool_input, dict):
                        query = html.escape(tool_input.get('query', ''))
                        parts_html.append(tool_summary('&#127760;', f'web search: {query}'))
                    elif part['name'] == 'WebFetch' and isinstance(tool_input, dict):
                        url = tool_input.get('url', '')
                        safe_url = html.escape(url, quote=True)
                        parts_html.append(tool_summary(
                            '&#127760;',
                            f'<a href="{safe_url}">{html.escape(url)}</a>',
                            detail=tool_input.get('prompt', '')))
                    else:
                        if isinstance(tool_input, dict):
                            input_display = json.dumps(tool_input, indent=2)
                        else:
                            input_display = str(tool_input)
                        input_escaped = html.escape(input_display)
                        parts_html.append(f'''<details class="tool-use">
  <summary>&#128295; {tool_name}</summary>
  <pre class="tool-input"><code>{input_escaped}</code></pre>
</details>''')
            content = '\n'.join(parts_html)
            msg_html.append(f'''<div class="message assistant-message" id="msg-{msg_idx}">
  <a class="message-label assistant-label" href="#msg-{msg_idx}" onclick="updateHash(this)">Assistant</a>
  <div class="message-content">{content}</div>
</div>''')
            msg_idx += 1

    body = '\n'.join(msg_html)

    return f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{html.escape(title)}</title>
<style>
* {{ margin: 0; padding: 0; box-sizing: border-box; }}
html {{ font-size: 1.5em; }}
:root {{
  --bg: #ffffff;
  --fg: #111827;
  --fg-muted: #4b5563;
  --fg-faint: #9ca3af;
  --border: #d1d5db;
  --border-light: #e5e7eb;
  --card-bg: #f9fafb;
  --msg-bg: #ffffff;
  --msg-shadow: rgba(0,0,0,0.08);
  --code-bg: #1e1e2e;
  --code-fg: #cdd6f4;
  --inline-code-bg: #e5e7eb;
  --inline-code-fg: #be185d;
  --link: #2563eb;
  --user-accent: #2563eb;
  --assistant-accent: #059669;
  --table-header-bg: #f3f4f6;
  --table-stripe-bg: #f9fafb;
  --ask-bg: #f9fafb;
  --ask-selected-bg: #eff6ff;
  --copy-btn-hover: #111827;
  --diff-add-bg: rgba(166,227,161,0.2);
  --diff-add-fg: #166534;
  --diff-del-bg: rgba(243,139,168,0.2);
  --diff-del-fg: #991b1b;
  --tts-highlight: rgba(37,99,235,0.12);
}}
body.dark {{
  --bg: #0f172a;
  --fg: #e2e8f0;
  --fg-muted: #94a3b8;
  --fg-faint: #64748b;
  --border: #334155;
  --border-light: #1e293b;
  --card-bg: #1e293b;
  --msg-bg: #1e293b;
  --msg-shadow: rgba(0,0,0,0.3);
  --code-bg: #0f172a;
  --code-fg: #cdd6f4;
  --inline-code-bg: #334155;
  --inline-code-fg: #f472b6;
  --link: #60a5fa;
  --user-accent: #3b82f6;
  --assistant-accent: #10b981;
  --table-header-bg: #1e293b;
  --table-stripe-bg: #162032;
  --ask-bg: #1e293b;
  --ask-selected-bg: #1e3a5f;
  --copy-btn-hover: #e2e8f0;
  --diff-add-bg: rgba(166,227,161,0.15);
  --diff-add-fg: #a6e3a1;
  --diff-del-bg: rgba(243,139,168,0.15);
  --diff-del-fg: #f38ba8;
  --tts-highlight: rgba(96,165,250,0.18);
}}
body {{
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  background: var(--bg);
  color: var(--fg);
  line-height: 1.6;
}}
.accent-bar {{ height: 4px; background: linear-gradient(90deg, #2563eb, #059669); }}
.container {{ max-width: 1350px; margin: 0 auto; padding: 2rem 1.5rem; margin-right: 180px; }}
body.no-minimap .container {{ margin-right: auto; }}
body.no-minimap .minimap {{ display: none; }}
header {{ margin-bottom: 2rem; display: flex; justify-content: space-between; align-items: flex-start; }}
header h1 {{ font-size: 1.75rem; font-weight: 700; color: var(--fg); }}
header .subtitle {{ font-size: 0.9rem; color: var(--fg-muted); margin-top: 0.25rem; }}
.settings-btn {{
  background: none;
  border: none;
  font-size: 1.5rem;
  cursor: pointer;
  opacity: 0.5;
  transition: opacity 0.2s;
  padding: 0.25rem;
  line-height: 1;
}}
.settings-btn:hover {{ opacity: 1; }}
.modal-overlay {{
  display: none;
  position: fixed;
  inset: 0;
  background: rgba(0,0,0,0.5);
  z-index: 200;
  justify-content: center;
  align-items: center;
}}
.modal-overlay.open {{ display: flex; }}
.modal {{
  background: var(--msg-bg);
  border-radius: 12px;
  padding: 1.5rem;
  min-width: 320px;
  max-width: 400px;
  box-shadow: 0 8px 30px rgba(0,0,0,0.3);
  color: var(--fg);
}}
.modal-header {{
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 1.25rem;
}}
.modal-header h2 {{ font-size: 1.1rem; font-weight: 700; }}
.modal-close {{
  background: none;
  border: none;
  font-size: 1.5rem;
  cursor: pointer;
  color: var(--fg-muted);
  line-height: 1;
}}
.modal-close:hover {{ color: var(--fg); }}
.setting-row {{
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 0.6rem 0;
  border-bottom: 1px solid var(--border-light);
}}
.setting-label {{
  font-weight: 600;
  font-size: 0.85rem;
}}
.setting-control {{
  display: flex;
  align-items: center;
  gap: 0.5rem;
  font-size: 0.8rem;
  color: var(--fg-muted);
}}
.keybinds {{
  margin-top: 1rem;
}}
.keybinds h3 {{
  font-size: 0.8rem;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--fg-muted);
  margin-bottom: 0.5rem;
}}
.keybind {{
  font-size: 0.8rem;
  color: var(--fg-muted);
  padding: 0.25rem 0;
}}
.keybind kbd {{
  display: inline-block;
  background: var(--card-bg);
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 0.1rem 0.4rem;
  font-family: inherit;
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--fg);
  margin-right: 0.4rem;
  min-width: 1.5rem;
  text-align: center;
}}
.toggle-switch {{
  position: relative;
  width: 2.5rem;
  height: 1.4rem;
  background: var(--border);
  border-radius: 0.7rem;
  cursor: pointer;
  transition: background 0.2s;
}}
.toggle-switch.active {{ background: #2563eb; }}
.toggle-switch::after {{
  content: '';
  position: absolute;
  top: 0.15rem;
  left: 0.15rem;
  width: 1.1rem;
  height: 1.1rem;
  background: #fff;
  border-radius: 50%;
  transition: transform 0.2s;
}}
.toggle-switch.active::after {{ transform: translateX(1.1rem); }}
.setting-control select {{
  font-family: inherit;
  font-size: 0.8rem;
  color: var(--fg);
  background: var(--card-bg);
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 0.2rem 0.3rem;
  max-width: 12rem;
}}
.setting-control input[type=range] {{
  width: 7rem;
  accent-color: #2563eb;
}}
.setting-row.setting-sub {{ padding-left: 0.9rem; }}
.setting-row.setting-sub .setting-label {{ font-weight: 500; color: var(--fg-muted); }}
.header-btns {{ display: flex; align-items: flex-start; gap: 0.1rem; }}
.tts-bar {{
  display: none;
  position: fixed;
  bottom: 1rem;
  left: 50%;
  transform: translateX(-50%);
  z-index: 50;
  align-items: center;
  gap: 0.3rem;
  background: var(--card-bg);
  border: 1px solid var(--border);
  border-radius: 999px;
  box-shadow: 0 4px 16px var(--msg-shadow);
  padding: 0.35rem 0.7rem;
}}
body.tts-active .tts-bar {{ display: flex; }}
.tts-bar button {{
  background: none;
  border: none;
  color: var(--fg);
  font-size: 1rem;
  line-height: 1;
  cursor: pointer;
  opacity: 0.65;
  transition: opacity 0.2s;
  padding: 0.2rem 0.3rem;
}}
.tts-bar button:hover {{ opacity: 1; }}
.tts-progress {{
  font-size: 0.75rem;
  color: var(--fg-muted);
  font-variant-numeric: tabular-nums;
  min-width: 5rem;
  text-align: center;
}}
.tts-block {{ position: relative; }}
.tts-block-btn {{
  position: absolute;
  /* tucked into the message's left padding (1.5rem) */
  left: -1.45rem;
  top: 0.1rem;
  width: 1.2rem;
  height: 1.2rem;
  padding: 0;
  border: none;
  background: none;
  color: var(--fg-muted);
  font-size: 0.75rem;
  line-height: 1;
  cursor: pointer;
  opacity: 0;
  transition: opacity 0.15s;
}}
/* descendant, not child: in a list or table the button sits in the first item or cell */
.tts-block:hover .tts-block-btn {{ opacity: 0.6; }}
.tts-block-btn:hover, .tts-block-btn:focus-visible {{ opacity: 1; }}
/* Touch devices have no hover, so keep the speakers faintly visible */
@media (hover: none) {{
  .tts-block-btn {{ opacity: 0.3; }}
}}
.tts-block.speaking {{
  background: var(--tts-highlight);
  box-shadow: 0 0 0 0.3rem var(--tts-highlight);
  border-radius: 2px;
}}
.tts-block.speaking .tts-block-btn {{ opacity: 1; color: var(--assistant-accent); }}
.message.speaking {{
  box-shadow: 0 0 0 2px var(--assistant-accent), 0 1px 3px var(--msg-shadow);
}}
.message {{
  background: var(--msg-bg);
  border-radius: 8px;
  padding: 1.25rem 1.5rem;
  margin-bottom: 1rem;
  box-shadow: 0 1px 3px var(--msg-shadow);
  border-left: 4px solid transparent;
}}
.user-message {{ border-left-color: var(--user-accent); }}
.assistant-message {{ border-left-color: var(--assistant-accent); }}
body.chat-mode .container {{ max-width: 100%; padding: 2rem 3rem; margin-right: 180px; }}
body.chat-mode.no-minimap .container {{ margin-right: 0; }}
body.chat-mode .message {{ max-width: 75%; }}
body.chat-mode .user-message {{
  margin-left: auto;
  border-left: none;
  border-right: 4px solid var(--user-accent);
}}
body.chat-mode .assistant-message {{
  margin-right: auto;
}}
.message-label {{
  display: block;
  font-size: 0.75rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  margin-bottom: 0.5rem;
  text-decoration: none;
  cursor: pointer;
}}
.message-label:hover {{ opacity: 0.7; }}
.message.active {{
  box-shadow: 0 0 0 2px var(--user-accent), 0 1px 3px var(--msg-shadow);
}}
.user-label {{ color: var(--user-accent); }}
.assistant-label {{ color: var(--assistant-accent); }}
.note-message {{
  border-left-color: var(--fg-faint);
  background: var(--card-bg);
  color: var(--fg-muted);
  font-size: 0.9rem;
  font-style: italic;
}}
.note-label {{ color: var(--fg-faint); font-style: normal; }}
.message-content p {{ margin-bottom: 0.5rem; }}
.message-content h1 {{ font-size: 1.4rem; margin: 1rem 0 0.5rem; }}
.message-content h2 {{ font-size: 1.2rem; margin: 0.8rem 0 0.4rem; }}
.message-content h3 {{ font-size: 1.05rem; margin: 0.6rem 0 0.3rem; }}
.message-content ul, .message-content ol {{ padding-left: 1.5rem; margin-bottom: 0.5rem; }}
.message-content li {{ margin-bottom: 0.25rem; }}
.message-content a {{ color: var(--link); text-decoration: none; }}
.message-content a:hover {{ text-decoration: underline; }}
.message-content table {{
  border-collapse: collapse;
  width: 100%;
  margin: 0.75rem 0;
  font-size: 0.85rem;
}}
.message-content th, .message-content td {{
  border: 1px solid var(--border);
  padding: 0.4rem 0.75rem;
  text-align: left;
}}
.message-content th {{
  background: var(--table-header-bg);
  font-weight: 600;
}}
.message-content tr:nth-child(even) {{
  background: var(--table-stripe-bg);
}}
.code-block-wrap {{
  position: relative;
}}
.code-copy-btn {{
  position: absolute;
  top: 0.4rem;
  right: 0.4rem;
  z-index: 1;
}}
.code-block {{
  background: var(--code-bg);
  color: var(--code-fg);
  border-radius: 6px;
  padding: 1rem;
  overflow-x: auto;
  font-family: "JetBrains Mono", "Fira Code", "Cascadia Code", Menlo, Consolas, monospace;
  font-size: 0.85rem;
  line-height: 1.5;
  margin: 0.75rem 0;
}}
.code-lang {{
  display: inline-block;
  font-size: 0.7rem;
  color: var(--fg-muted);
  text-transform: uppercase;
  letter-spacing: 0.05em;
  margin-bottom: 0.25rem;
}}
.inline-code {{
  background: var(--inline-code-bg);
  color: var(--inline-code-fg);
  padding: 0.15em 0.4em;
  border-radius: 4px;
  font-family: "JetBrains Mono", "Fira Code", Menlo, Consolas, monospace;
  font-size: 0.85em;
}}
.diff-add {{ background: var(--diff-add-bg); color: var(--diff-add-fg); display: block; line-height: 1.4; }}
.diff-del {{ background: var(--diff-del-bg); color: var(--diff-del-fg); display: block; line-height: 1.4; }}
.diff-hunk {{ color: #cba6f7; display: block; }}
.tool-use {{
  border: 1px solid var(--border);
  border-radius: 6px;
  margin: 0.75rem 0;
  font-size: 0.85rem;
}}
.tool-use summary {{
  padding: 0.5rem 0.75rem;
  cursor: pointer;
  color: var(--fg-muted);
  font-weight: 500;
  background: var(--card-bg);
  border-radius: 6px;
}}
.tool-use[open] summary {{ border-radius: 6px 6px 0 0; border-bottom: 1px solid var(--border); }}
.tool-input {{
  background: var(--code-bg);
  color: var(--code-fg);
  padding: 0.75rem;
  margin: 0;
  border-radius: 0 0 6px 6px;
  overflow-x: auto;
  font-family: "JetBrains Mono", "Fira Code", Menlo, Consolas, monospace;
  font-size: 0.8rem;
  line-height: 1.4;
}}
.tool-bash-header {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0.5rem 0.75rem 0;
}}
.tool-bash-label {{
  font-size: 0.75rem;
  color: var(--fg-muted);
  font-weight: 500;
}}
.copy-btn {{
  font-size: 0.65rem;
  font-weight: 600;
  color: var(--fg-muted);
  background: transparent;
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 0.2rem 0.5rem;
  cursor: pointer;
  transition: all 0.15s ease;
  white-space: nowrap;
}}
.copy-btn:hover {{ color: var(--copy-btn-hover); border-color: var(--fg-faint); }}
.copy-btn.copied {{
  color: var(--assistant-accent);
  border-color: var(--assistant-accent);
  animation: copy-flash 1.5s ease forwards;
}}
@keyframes copy-flash {{
  0% {{ color: var(--assistant-accent); border-color: var(--assistant-accent); }}
  70% {{ color: var(--assistant-accent); border-color: var(--assistant-accent); }}
  100% {{ color: var(--fg-muted); border-color: var(--border); }}
}}
.tool-bash > .tool-input {{
  border-radius: 0 0 6px 6px;
}}
.tool-bash:not(details) > .tool-input {{
  border-radius: 0 0 6px 6px;
}}
.tool-bash-preview {{
  list-style: none;
  padding: 0;
  background: var(--card-bg);
  border-radius: 6px;
  position: relative;
}}
.tool-bash-preview::-webkit-details-marker {{ display: none; }}
.tool-bash-preview::after {{
  content: '\\25BC';
  position: absolute;
  right: 0.75rem;
  bottom: 0.5rem;
  font-size: 0.6rem;
  color: var(--fg-faint);
  transition: transform 0.2s ease;
}}
details[open] > .tool-bash-preview::after {{
  content: '\\25B2';
}}
.tool-preview-code {{
  border-radius: 0 0 6px 6px;
  margin: 0;
  cursor: pointer;
}}
details[open] .tool-preview-code {{
  display: none;
}}
details.tool-use[open] > .tool-bash-preview {{
  border-radius: 6px 6px 0 0;
  border-bottom: 1px solid var(--border);
}}
.fade-line {{ opacity: 0.35; }}
.tool-write summary {{
  display: block;
}}
.tool-write-summary {{
  display: flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.5rem 0.75rem;
}}
.tool-write-icon {{
  font-size: 0.85rem;
  flex-shrink: 0;
}}
.tool-write-path {{
  font-family: "JetBrains Mono", "Fira Code", Menlo, Consolas, monospace;
  font-size: 0.8rem;
  color: var(--link);
  word-break: break-all;
}}
.ask-question {{
  border: 1px solid var(--border);
  border-radius: 8px;
  margin: 0.75rem 0;
  overflow: hidden;
  background: var(--ask-bg);
}}
.ask-header {{
  font-size: 0.65rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--fg-muted);
  padding: 0.6rem 0.85rem 0;
}}
.ask-text {{
  font-size: 0.85rem;
  font-weight: 600;
  color: var(--fg);
  padding: 0.25rem 0.85rem 0.5rem;
}}
.ask-options {{
  border-top: 1px solid var(--border-light);
}}
.ask-option {{
  display: flex;
  align-items: baseline;
  gap: 0.5rem;
  padding: 0.5rem 0.85rem;
  border-bottom: 1px solid var(--border-light);
  color: var(--fg-muted);
  font-size: 0.8rem;
}}
.ask-option:last-child {{ border-bottom: none; }}
.ask-option-selected {{
  background: var(--ask-selected-bg);
  color: var(--fg);
}}
.ask-radio {{
  font-size: 0.7rem;
  color: var(--border);
  flex-shrink: 0;
}}
.ask-radio-selected {{
  color: var(--user-accent);
}}
.ask-option-label {{
  font-weight: 600;
  white-space: nowrap;
}}
.ask-option-desc {{
  color: var(--fg-muted);
  font-size: 0.75rem;
}}
footer {{
  text-align: center;
  color: var(--fg-faint);
  font-size: 0.8rem;
  margin-top: 2rem;
  padding-top: 1rem;
  border-top: 1px solid var(--border-light);
}}
.minimap {{
  position: fixed;
  right: 0;
  top: 0;
  width: 180px;
  height: 100vh;
  background: var(--bg);
  border-left: 1px solid var(--border);
  overflow: hidden;
  cursor: pointer;
  z-index: 100;
  opacity: 0.7;
  transition: opacity 0.2s;
}}
.minimap:hover {{ opacity: 1; }}
.minimap-content {{
  position: absolute;
  top: 0;
  left: 0;
  transform-origin: top left;
  pointer-events: none;
  width: var(--minimap-source-width, 1350px);
}}
.minimap-content .container {{
  max-width: none;
  padding: 0.5rem;
}}
.minimap-content .minimap,
.minimap-content .header-controls,
.minimap-content .copy-btn,
.minimap-content .tts-block-btn,
.minimap-content .code-copy-btn {{
  display: none !important;
}}
.minimap-jump {{
  position: absolute;
  left: 0;
  right: 0;
  height: 20px;
  background: var(--card-bg);
  border: none;
  color: var(--fg-faint);
  font-size: 0.5rem;
  cursor: pointer;
  z-index: 2;
  opacity: 0.6;
  transition: opacity 0.2s;
}}
.minimap-jump:hover {{ opacity: 1; color: var(--fg); }}
.minimap-jump-top {{ top: 0; border-bottom: 1px solid var(--border); }}
.minimap-jump-bottom {{ bottom: 0; border-top: 1px solid var(--border); }}
.minimap-viewport {{
  position: absolute;
  left: 0;
  right: 0;
  background: var(--user-accent);
  opacity: 0.1;
  border-top: 2px solid var(--user-accent);
  border-bottom: 2px solid var(--user-accent);
  pointer-events: none;
}}
/* Phones and narrow windows: the desktop sizing (24px base font, a 180px
   minimap gutter, 3rem chat padding, 75%-wide bubbles) leaves only a
   sliver for text, so drop the minimap and use the full width. */
@media (max-width: 768px) {{
  html {{ font-size: 1em; }}
  .container,
  body.chat-mode .container {{ margin-right: auto; padding: 1rem 0.6rem; }}
  .minimap, #minimapToggle {{ display: none !important; }}
  .setting-row:has(#minimapToggle) {{ display: none; }}
  .keybinds {{ display: none; }}
  header {{ margin-bottom: 1rem; }}
  header h1 {{ font-size: 1.4rem; }}
  .subtitle, .message-content {{ overflow-wrap: anywhere; }}
  .message {{ padding: 0.9rem 0.9rem 0.9rem 1.5rem; }}
  body.chat-mode .message {{ max-width: 92%; }}
  body.chat-mode .user-message {{ padding: 0.9rem 1.2rem 0.9rem 1.5rem; }}
  .message-content table {{ display: block; overflow-x: auto; }}
  .ask-option {{ flex-wrap: wrap; }}
  .ask-option-label {{ white-space: normal; }}
  .modal {{ min-width: 0; width: calc(100vw - 2rem); max-height: calc(100vh - 2rem); overflow-y: auto; }}
  .setting-control select {{ max-width: 9rem; }}
  .tts-bar {{ bottom: max(1rem, env(safe-area-inset-bottom)); }}
}}
</style>
</head>
<body class="dark chat-mode">
<div class="accent-bar"></div>
<div class="container">
<header>
  <div>
    <h1>{html.escape(title)}</h1>
    <div class="subtitle">{today} &middot; {html.escape(project_dir)}</div>
  </div>
  <div class="header-btns">
    <button class="settings-btn" onclick="document.getElementById('settingsModal').classList.add('open')" title="Settings">&#9881;&#65039;</button>
  </div>
</header>
<div class="modal-overlay" id="settingsModal" onclick="if(event.target===this)this.classList.remove('open')">
  <div class="modal">
    <div class="modal-header">
      <h2>Settings</h2>
      <button class="modal-close" onclick="document.getElementById('settingsModal').classList.remove('open')">&times;</button>
    </div>
    <div class="modal-body">
      <div class="setting-row">
        <span class="setting-label">Layout</span>
        <div class="setting-control">
          <span>Linear</span>
          <div class="toggle-switch" id="viewToggle" onclick="toggleView()"></div>
          <span>Chat</span>
        </div>
      </div>
      <div class="setting-row">
        <span class="setting-label">Theme</span>
        <div class="setting-control">
          <span>&#9728;&#65039;</span>
          <div class="toggle-switch" id="themeToggle" onclick="toggleTheme()"></div>
          <span>&#127769;</span>
        </div>
      </div>
      <div class="setting-row">
        <span class="setting-label">Minimap</span>
        <div class="setting-control">
          <span>Off</span>
          <div class="toggle-switch active" id="minimapToggle" onclick="toggleMinimap()"></div>
          <span>On</span>
        </div>
      </div>
      <div class="setting-row" id="ttsRow">
        <span class="setting-label">Read aloud</span>
        <div class="setting-control">
          <span>Off</span>
          <div class="toggle-switch" id="ttsToggle" onclick="toggleTTS()"></div>
          <span>On</span>
        </div>
      </div>
      <div class="setting-row setting-sub" id="ttsVoiceUserRow">
        <span class="setting-label">User voice</span>
        <div class="setting-control">
          <select id="ttsVoiceUser" onchange="ttsSetVoice('user', this.value)"><option value="">Browser default</option></select>
        </div>
      </div>
      <div class="setting-row setting-sub" id="ttsVoiceAssistantRow">
        <span class="setting-label">Assistant voice</span>
        <div class="setting-control">
          <select id="ttsVoiceAssistant" onchange="ttsSetVoice('assistant', this.value)"><option value="">Browser default</option></select>
        </div>
      </div>
      <div class="setting-row setting-sub" id="ttsRateRow">
        <span class="setting-label">Speed</span>
        <div class="setting-control">
          <input type="range" id="ttsRate" min="0.5" max="2" step="0.1" value="1" oninput="ttsSetRate(this.value)">
          <span id="ttsRateLabel">1.0&times;</span>
        </div>
      </div>
      <div class="keybinds">
        <h3>Keyboard Shortcuts</h3>
        <div class="keybind"><kbd>j</kbd> Next message</div>
        <div class="keybind"><kbd>k</kbd> Previous message</div>
        <div class="keybind"><kbd>m</kbd> Toggle minimap</div>
        <div class="keybind"><kbd>p</kbd> Play / pause read-aloud</div>
        <div class="keybind"><kbd>Esc</kbd> Close settings</div>
      </div>
    </div>
  </div>
</div>
{body}
<footer>Exported &middot; {now}</footer>
</div>
<div class="minimap" id="minimap">
  <button class="minimap-jump minimap-jump-top" onclick="window.scrollTo({{top:0,behavior:'smooth'}})" title="Scroll to top">&#9650;</button>
  <div class="minimap-content" id="minimapContent">
  </div>
  <div class="minimap-viewport" id="minimapViewport"></div>
  <button class="minimap-jump minimap-jump-bottom" onclick="window.scrollTo({{top:document.documentElement.scrollHeight,behavior:'smooth'}})" title="Scroll to bottom">&#9660;</button>
</div>
<div class="tts-bar" id="ttsBar">
  <button onclick="ttsStep(-1)" title="Previous sentence">&#9198;</button>
  <button onclick="ttsPlayPause()" id="ttsPlayBtn" title="Play / pause (p)">&#9208;&#65039;</button>
  <button onclick="ttsStep(1)" title="Next sentence">&#9197;</button>
  <span class="tts-progress" id="ttsProgress">0 / 0</span>
  <button onclick="ttsStop()" title="Stop reading">&times;</button>
</div>
<script>
function copyCode(btn) {{
  var code = btn.getAttribute('data-code');
  // Decode HTML entities
  var ta = document.createElement('textarea');
  ta.innerHTML = code;
  navigator.clipboard.writeText(ta.value).then(function() {{
    var orig = btn.textContent;
    btn.textContent = 'Copied!';
    btn.classList.add('copied');
    setTimeout(function() {{
      btn.textContent = orig;
      btn.classList.remove('copied');
    }}, 1500);
  }});
  // Prevent details toggle when clicking copy
  event.stopPropagation();
  event.preventDefault();
}}
function toggleView() {{
  var toggle = document.getElementById('viewToggle');
  var isChat = document.body.classList.toggle('chat-mode');
  toggle.classList.toggle('active', isChat);
  localStorage.setItem('viewMode', isChat ? 'chat' : 'linear');
}}
function toggleMinimap() {{
  var toggle = document.getElementById('minimapToggle');
  var hidden = document.body.classList.toggle('no-minimap');
  toggle.classList.toggle('active', !hidden);
  localStorage.setItem('minimap', hidden ? 'off' : 'on');
  if (!hidden && window.minimapRelayout) setTimeout(window.minimapRelayout, 50);
}}
function toggleTheme() {{
  var toggle = document.getElementById('themeToggle');
  var isDark = document.body.classList.toggle('dark');
  toggle.classList.toggle('active', isDark);
  localStorage.setItem('theme', isDark ? 'dark' : 'light');
}}
(function() {{
  var savedTheme = localStorage.getItem('theme');
  var wantLight = savedTheme === 'light' || (!savedTheme && window.matchMedia('(prefers-color-scheme: light)').matches);
  if (wantLight) {{
    document.body.classList.remove('dark');
  }} else {{
    document.getElementById('themeToggle').classList.add('active');
  }}
  // Chat is the default layout; only an explicit choice of linear turns it off
  if (localStorage.getItem('viewMode') === 'linear') {{
    document.body.classList.remove('chat-mode');
  }} else {{
    document.getElementById('viewToggle').classList.add('active');
  }}
  if (localStorage.getItem('minimap') === 'off') {{
    document.body.classList.add('no-minimap');
    document.getElementById('minimapToggle').classList.remove('active');
  }}
}})();
document.querySelectorAll('details.tool-use').forEach(function(el) {{
  el.addEventListener('toggle', function() {{
    var open = el.open;
    document.querySelectorAll('details.tool-use').forEach(function(d) {{
      d.open = open;
    }});
  }});
}});
// Hash and navigation
function updateHash(el) {{
  history.replaceState(null, '', el.getAttribute('href'));
}}
var allMessages = document.querySelectorAll('.message');
var currentIdx = -1;
function navigateMsg(dir) {{
  var next = currentIdx + dir;
  if (next < 0) next = 0;
  if (next >= allMessages.length) next = allMessages.length - 1;
  currentIdx = next;
  var msg = allMessages[currentIdx];
  msg.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
  history.replaceState(null, '', '#' + msg.id);
  allMessages.forEach(function(m) {{ m.classList.remove('active'); }});
  msg.classList.add('active');
}}
// Find current message based on scroll position
function findCurrentMsg() {{
  var scrollTop = window.scrollY + 100;
  for (var i = allMessages.length - 1; i >= 0; i--) {{
    if (allMessages[i].offsetTop <= scrollTop) {{
      currentIdx = i;
      return;
    }}
  }}
  currentIdx = 0;
}}
document.addEventListener('keydown', function(e) {{
  if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA' || e.target.tagName === 'SELECT') return;
  if (e.key === 'Escape') {{ document.getElementById('settingsModal').classList.remove('open'); }}
  if (e.key === 'j') {{ if (currentIdx < 0) findCurrentMsg(); navigateMsg(1); e.preventDefault(); }}
  if (e.key === 'k') {{ if (currentIdx < 0) findCurrentMsg(); navigateMsg(-1); e.preventDefault(); }}
  if (e.key === 'm') {{ toggleMinimap(); }}
  if (e.key === 'p') {{ ttsPlayPause(); e.preventDefault(); }}
}});
// Read-aloud (Web Speech API)
var ttsSupported = 'speechSynthesis' in window;
var ttsChunks = [], ttsBlocks = [], ttsIdx = 0, ttsGen = 0;
var ttsLastMsg = -1, ttsLastBlock = -1;
var ttsState = 'idle', ttsRate = 1;
var ttsVoiceNames = {{ user: null, assistant: null }};
var TTS_BLOCK_SEL = ':scope > p, :scope > h1, :scope > h2, :scope > h3, :scope > h4, :scope > ul, :scope > ol, :scope > blockquote, :scope > table, :scope > .ask-question';
function ttsSplit(text) {{
  var out = [];
  (text.match(/[^.!?]+[.!?]*/g) || []).forEach(function(s) {{
    s = s.trim();
    if (!s) return;
    // Chrome cuts off utterances longer than ~15s, so keep each piece short
    while (s.length > 220) {{
      var cut = s.lastIndexOf(' ', 220);
      if (cut < 60) cut = 220;
      out.push(s.slice(0, cut));
      s = s.slice(cut).trim();
    }}
    if (s) out.push(s);
  }});
  return out;
}}
function ttsBlockText(el) {{
  var clone = el.cloneNode(true);
  // Reading bash commands and diffs aloud is useless — prose only
  clone.querySelectorAll('pre, .tool-use, .copy-btn, .tts-block-btn').forEach(function(n) {{ n.remove(); }});
  return clone.innerText.replace(/\\s+/g, ' ').trim();
}}
function ttsCollect() {{
  ttsChunks = [];
  ttsBlocks = [];
  allMessages.forEach(function(msg, i) {{
    if (msg.classList.contains('note-message')) return;
    var content = msg.querySelector('.message-content');
    if (!content) return;
    // No spoken "User said:" prefix -- the two voices mark who is talking
    var role = msg.classList.contains('user-message') ? 'user' : 'assistant';
    content.querySelectorAll(TTS_BLOCK_SEL).forEach(function(el) {{
      if (el.classList.contains('tool-use')) return;
      var text = ttsBlockText(el);
      if (!text) return;
      var b = ttsBlocks.length;
      ttsBlocks.push(el);
      ttsSplit(text).forEach(function(s) {{ ttsChunks.push({{ text: s, msg: i, block: b, role: role }}); }});
    }});
  }});
}}
function ttsHighlight(chunk) {{
  if (chunk.block === ttsLastBlock) return;
  ttsLastBlock = chunk.block;
  ttsBlocks.forEach(function(b) {{ b.classList.remove('speaking'); }});
  var el = ttsBlocks[chunk.block];
  if (!el) return;
  el.classList.add('speaking');
  if (chunk.msg !== ttsLastMsg) {{
    ttsLastMsg = chunk.msg;
    allMessages.forEach(function(m) {{ m.classList.remove('speaking'); }});
    if (allMessages[chunk.msg]) allMessages[chunk.msg].classList.add('speaking');
    currentIdx = chunk.msg;
  }}
  // Only scroll when the block has drifted out of comfortable view
  var r = el.getBoundingClientRect();
  if (r.top < 48 || r.bottom > window.innerHeight - 96) {{
    el.scrollIntoView({{ behavior: 'smooth', block: 'center' }});
  }}
}}
function ttsClearHighlight() {{
  ttsLastMsg = -1;
  ttsLastBlock = -1;
  ttsBlocks.forEach(function(b) {{ b.classList.remove('speaking'); }});
  allMessages.forEach(function(m) {{ m.classList.remove('speaking'); }});
}}
function ttsUpdate() {{
  var p = document.getElementById('ttsProgress');
  if (p) p.textContent = Math.min(ttsIdx + 1, ttsChunks.length) + ' / ' + ttsChunks.length;
  var b = document.getElementById('ttsPlayBtn');
  if (b) b.innerHTML = ttsState === 'playing' ? '&#9208;&#65039;' : '&#9654;&#65039;';
}}
function ttsVoiceFor(role) {{
  var want = ttsVoiceNames[role === 'user' ? 'user' : 'assistant'];
  if (!want) return null;
  var voices = speechSynthesis.getVoices();
  for (var i = 0; i < voices.length; i++) {{
    if (voices[i].name === want) return voices[i];
  }}
  return null;
}}
function ttsSpeak() {{
  if (ttsState !== 'playing') return;
  if (ttsIdx >= ttsChunks.length) {{ ttsStop(); return; }}
  var chunk = ttsChunks[ttsIdx];
  var gen = ttsGen;
  var u = new SpeechSynthesisUtterance(chunk.text);
  u.rate = ttsRate;
  var voice = ttsVoiceFor(chunk.role);
  if (voice) {{ u.voice = voice; u.lang = voice.lang; }}
  u.onstart = function() {{ if (gen === ttsGen) ttsHighlight(chunk); }};
  u.onend = function() {{ if (gen === ttsGen) {{ ttsIdx++; ttsSpeak(); ttsUpdate(); }} }};
  u.onerror = function(e) {{
    if (gen !== ttsGen || e.error === 'interrupted' || e.error === 'canceled') return;
    ttsIdx++; ttsSpeak(); ttsUpdate();
  }};
  speechSynthesis.speak(u);
  ttsUpdate();
}}
function ttsPlayFrom(idx) {{
  if (!ttsSupported || !ttsChunks.length) return;
  ttsGen++;
  speechSynthesis.cancel();
  document.body.classList.add('tts-active');
  document.getElementById('ttsToggle').classList.add('active');
  ttsIdx = Math.max(0, Math.min(ttsChunks.length - 1, idx));
  ttsClearHighlight();
  ttsState = 'playing';
  setTimeout(ttsSpeak, 50);
  ttsUpdate();
}}
function ttsStart() {{
  if (!ttsSupported) return;
  if (!ttsChunks.length) ttsCollect();
  ttsPlayFrom(ttsIdx);
}}
function ttsStop() {{
  ttsGen++;
  ttsState = 'idle';
  if (ttsSupported) speechSynthesis.cancel();
  ttsIdx = 0;
  ttsClearHighlight();
  document.body.classList.remove('tts-active');
  document.getElementById('ttsToggle').classList.remove('active');
  ttsUpdate();
}}
function ttsPause() {{
  // cancel() cuts off mid-sentence; pause() would coast to the end of it.
  // The sentence is replayed from its start on resume.
  ttsGen++;
  ttsState = 'paused';
  if (ttsSupported) speechSynthesis.cancel();
  ttsUpdate();
}}
function ttsPlayPause() {{
  if (!ttsSupported) return;
  if (ttsState === 'playing') ttsPause();
  else ttsStart();
}}
function toggleTTS() {{
  if (ttsState === 'idle') ttsStart(); else ttsStop();
}}
function ttsStep(dir) {{
  if (ttsState === 'idle') return;
  ttsPlayFrom(ttsIdx + dir);
}}
function ttsPlayBlock(el) {{
  if (!ttsChunks.length) ttsCollect();
  var b = ttsBlocks.indexOf(el);
  if (b < 0) return;
  if (ttsState === 'playing' && ttsChunks[ttsIdx] && ttsChunks[ttsIdx].block === b) {{
    ttsPause();
    return;
  }}
  for (var i = 0; i < ttsChunks.length; i++) {{
    if (ttsChunks[i].block === b) {{ ttsPlayFrom(i); return; }}
  }}
}}
function ttsAddBlockButtons() {{
  ttsBlocks.forEach(function(el) {{
    el.classList.add('tts-block');
    var btn = document.createElement('button');
    btn.className = 'tts-block-btn';
    btn.type = 'button';
    btn.title = 'Read aloud from here';
    btn.setAttribute('aria-label', 'Read aloud from here');
    btn.innerHTML = '&#128266;';
    btn.addEventListener('click', function(e) {{
      e.preventDefault();
      e.stopPropagation();
      ttsPlayBlock(el);
    }});
    // A button is not a valid child of ul/ol/table, so nest it in the first
    // item or cell — the block is the positioned ancestor either way
    var host = el;
    if (el.tagName === 'UL' || el.tagName === 'OL') host = el.querySelector('li') || null;
    else if (el.tagName === 'TABLE') host = el.querySelector('th, td') || null;
    if (!host) return;
    host.insertBefore(btn, host.firstChild);
  }});
}}
function ttsSetVoice(role, name) {{
  var key = role === 'user' ? 'user' : 'assistant';
  ttsVoiceNames[key] = name || null;
  try {{ localStorage.setItem('ttsVoice-' + key, name); }} catch (e) {{}}
  // Re-say the current sentence so the new voice is audible right away
  if (ttsState !== 'idle') ttsStep(0);
}}
function ttsSetRate(v) {{
  ttsRate = parseFloat(v) || 1;
  document.getElementById('ttsRateLabel').innerHTML = ttsRate.toFixed(1) + '&times;';
  try {{ localStorage.setItem('ttsRate', String(ttsRate)); }} catch (e) {{}}
}}
(function() {{
  if (!ttsSupported) {{
    ['ttsRow', 'ttsVoiceUserRow', 'ttsVoiceAssistantRow', 'ttsRateRow'].forEach(function(id) {{
      var el = document.getElementById(id);
      if (el) el.style.display = 'none';
    }});
    return;
  }}
  try {{
    // One voice per role now; a single voice saved by an older page seeds both
    var legacy = localStorage.getItem('ttsVoice');
    ttsVoiceNames.user = localStorage.getItem('ttsVoice-user') || legacy || null;
    ttsVoiceNames.assistant = localStorage.getItem('ttsVoice-assistant') || legacy || null;
    var saved = parseFloat(localStorage.getItem('ttsRate'));
    if (saved) ttsRate = saved;
  }} catch (e) {{}}
  document.getElementById('ttsRate').value = ttsRate;
  document.getElementById('ttsRateLabel').innerHTML = ttsRate.toFixed(1) + '&times;';
  var sels = {{ user: document.getElementById('ttsVoiceUser'),
               assistant: document.getElementById('ttsVoiceAssistant') }};
  function fillVoices() {{
    var voices = speechSynthesis.getVoices();
    if (!voices.length) return;
    Object.keys(sels).forEach(function(role) {{
      var sel = sels[role];
      if (sel.getAttribute('data-filled') === String(voices.length)) return;
      sel.setAttribute('data-filled', String(voices.length));
      sel.innerHTML = '';
      var def = document.createElement('option');
      def.value = '';
      def.textContent = 'Browser default';
      sel.appendChild(def);
      voices.forEach(function(v) {{
        var o = document.createElement('option');
        o.value = v.name;
        o.textContent = v.name + ' (' + v.lang + ')';
        if (v.name === ttsVoiceNames[role]) o.selected = true;
        sel.appendChild(o);
      }});
    }});
  }}
  fillVoices();
  speechSynthesis.addEventListener('voiceschanged', fillVoices);
  // Collect up front so every prose block gets its own start-here speaker
  ttsCollect();
  ttsAddBlockButtons();
  window.addEventListener('beforeunload', function() {{ speechSynthesis.cancel(); }});
}})();
// Load anchor on page load
(function() {{
  var hash = window.location.hash;
  if (hash) {{
    var el = document.querySelector(hash);
    if (el) {{
      el.scrollIntoView({{ block: 'start' }});
      el.classList.add('active');
      var m = hash.match(/msg-(\\d+)/);
      if (m) currentIdx = parseInt(m[1]);
    }}
  }}
}})();
// Minimap
(function() {{
  var minimap = document.getElementById('minimap');
  var content = document.getElementById('minimapContent');
  var viewport = document.getElementById('minimapViewport');
  var container = document.querySelector('.container');
  var mapW = 180;

  // Clone page content into minimap
  var clone = container.cloneNode(true);
  content.appendChild(clone);

  var sourceW, scale, cloneH, maxScroll;

  var sc, mapH, contentH, maxScroll, contentPan;

  function layout() {{
    mapH = minimap.clientHeight;
    sc = mapW / container.offsetWidth;
    content.style.width = container.offsetWidth + 'px';
    content.style.transform = 'scale(' + sc + ')';
    contentH = clone.offsetHeight * sc;
    maxScroll = document.documentElement.scrollHeight - window.innerHeight;
    contentPan = 0;
  }}

  function frac() {{
    return maxScroll > 0 ? window.scrollY / maxScroll : 0;
  }}

  function update() {{
    maxScroll = document.documentElement.scrollHeight - window.innerHeight;
    var f = frac();
    var vpH = (window.innerHeight / document.documentElement.scrollHeight) * contentH;
    var vpPos = f * (contentH - vpH); // position in content space

    // Pan content so viewport stays visible and centered when possible
    var idealPan = vpPos + vpH / 2 - mapH / 2;
    contentPan = Math.max(0, Math.min(contentH - mapH, idealPan));

    viewport.style.top = (vpPos - contentPan) + 'px';
    viewport.style.height = vpH + 'px';
    content.style.transform = 'scale(' + sc + ') translateY(' + (-contentPan / sc) + 'px)';
  }}

  function minimapYToFrac(y) {{
    // Convert minimap Y to document fraction
    var vpH = (window.innerHeight / document.documentElement.scrollHeight) * contentH;
    var contentY = y + contentPan; // position in content space
    var f = contentY / (contentH - vpH);
    return Math.max(0, Math.min(1, f));
  }}

  layout();
  update();
  window.addEventListener('scroll', update);
  window.addEventListener('resize', function() {{ layout(); update(); }});
  window.minimapRelayout = function() {{ layout(); update(); }};

  // Interaction
  var dragging = false;
  var didDrag = false;
  var dragStartY = 0;
  var dragStartFrac = 0;

  minimap.addEventListener('mousedown', function(e) {{
    dragging = true;
    didDrag = false;
    dragStartY = e.clientY;
    dragStartFrac = frac();
    e.preventDefault();
  }});
  window.addEventListener('mousemove', function(e) {{
    if (!dragging) return;
    if (Math.abs(e.clientY - dragStartY) > 3) didDrag = true;
    if (!didDrag) return;
    var dy = e.clientY - dragStartY;
    // Scale so available drag distance reaches full range
    // Dragging down: remaining frac = 1 - startFrac, available pixels = screenH - startY
    // Dragging up: remaining frac = startFrac, available pixels = startY
    var pixelsAvail, fracRange;
    if (dy > 0) {{
      pixelsAvail = window.innerHeight - dragStartY;
      fracRange = 1 - dragStartFrac;
    }} else {{
      pixelsAvail = dragStartY;
      fracRange = dragStartFrac;
    }}
    var scale = pixelsAvail > 0 ? fracRange / pixelsAvail : 0;
    var newFrac = dragStartFrac + dy * scale;
    newFrac = Math.max(0, Math.min(1, newFrac));
    window.scrollTo({{ top: newFrac * maxScroll }});
  }});
  window.addEventListener('mouseup', function(e) {{
    if (dragging && !didDrag) {{
      // Click: map minimap Y to document position
      var mapRect = minimap.getBoundingClientRect();
      var y = e.clientY - mapRect.top;
      var vpH = parseFloat(viewport.style.height) || 0;
      window.scrollTo({{ top: minimapYToFrac(y - vpH / 2) * maxScroll, behavior: 'smooth' }});
    }}
    dragging = false;
    didDrag = false;
  }});
}})();
</script>
</body>
</html>'''


def project_slug(cwd):
    """Slugify a cwd the way the harness names its project directories.

    Every non-alphanumeric character becomes a dash -- not just '/'. A path
    like /home/u/git/d.rymcg.tech lives in -home-u-git-d-rymcg-tech, so
    replacing only slashes misses any path containing a dot.
    """
    return re.sub(r'[^a-zA-Z0-9]', '-', cwd)


def newest_jsonl(directory):
    files = [f for f in os.listdir(directory) if f.endswith('.jsonl')]
    if not files:
        return None
    files.sort(key=lambda f: os.path.getmtime(os.path.join(directory, f)), reverse=True)
    return os.path.join(directory, files[0])


def find_session(cwd=None):
    """Find the current session JSONL file."""
    if cwd is None:
        cwd = os.getcwd()
    projects_root = os.path.expanduser('~/.claude/projects')
    project_dirs = sorted(os.listdir(projects_root)) if os.path.isdir(projects_root) else []

    # The harness exports the live session id. Use it to pin the exact
    # transcript -- newest-mtime picks the wrong one once a session has been
    # resumed or forked, or when two sessions share a repo.
    live = None
    session_id = os.environ.get('CLAUDE_CODE_SESSION_ID')
    if session_id:
        for name in project_dirs:
            candidate = os.path.join(projects_root, name, f'{session_id}.jsonl')
            if os.path.isfile(candidate):
                live = candidate
                break

    # An explicit cwd still wins: only trust the live id inside that project.
    projects_dir = os.path.join(projects_root, project_slug(cwd))
    if os.path.isdir(projects_dir):
        if live and os.path.dirname(live) == projects_dir:
            return live
        path = newest_jsonl(projects_dir)
        if path:
            return path
    if live:
        return live

    # Last resort: the slug rules changed, so ask the transcripts themselves
    # which project directory records this cwd.
    best = None
    for name in project_dirs:
        path = newest_jsonl(os.path.join(projects_root, name))
        if path is None or transcript_cwd(path) != cwd:
            continue
        if best is None or os.path.getmtime(path) > os.path.getmtime(best):
            best = path
    if best:
        return best

    print(f"Error: no session transcript found for {cwd}", file=sys.stderr)
    sys.exit(1)


def transcript_cwd(filepath):
    """Read the cwd recorded in a transcript, or None."""
    try:
        with open(filepath, 'r') as f:
            for _ in range(50):
                line = f.readline()
                if not line:
                    break
                try:
                    entry = json.loads(line.strip())
                except (json.JSONDecodeError, ValueError):
                    continue
                if entry.get('cwd'):
                    return entry['cwd']
    except OSError:
        pass
    return None


def first_user_message(filepath):
    """Extract the first user message for filename generation."""
    with open(filepath, 'r') as f:
        for line in f:
            try:
                entry = json.loads(line.strip())
            except (json.JSONDecodeError, ValueError):
                continue
            if entry.get('type') == 'user':
                content = entry.get('message', {}).get('content', '')
                if isinstance(content, str):
                    return strip_system_tags(content)
                elif isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get('type') == 'text':
                            t = strip_system_tags(block.get('text', ''))
                            if t:
                                return t
    return ''


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Export conversation to HTML')
    parser.add_argument('--jsonl', help='Path to JSONL file (auto-detected if omitted)')
    parser.add_argument('--output', '-o', default='/tmp/claude-export.html',
                        help='Output HTML path (default: /tmp/claude-export.html)')
    parser.add_argument('--title', default=None,
                        help='Page title (derived from output filename if omitted)')
    parser.add_argument('--cwd', help='Working directory for session detection')
    parser.add_argument('--first-message', action='store_true',
                        help='Print first user message and exit')
    parser.add_argument('--scan', action='store_true',
                        help='Report likely secrets in the rendered content and exit')
    args = parser.parse_args()

    jsonl_path = args.jsonl or find_session(args.cwd)

    if args.first_message:
        print(first_user_message(jsonl_path))
        return

    if args.scan:
        findings = scan_messages(parse_jsonl(jsonl_path, stats={}))
        for where, kind, preview in findings:
            print(f'{where}: [{kind}] {preview}')
        print(f'SCAN: {len(findings)} potential secret(s)'
              if findings else 'SCAN: clean')
        return

    project_dir = args.cwd or os.getcwd()

    title = args.title
    if not title:
        basename = os.path.splitext(os.path.basename(args.output))[0]
        title = basename.replace('-', ' ').replace('_', ' ').title()

    stats = {}
    messages = parse_jsonl(jsonl_path, stats=stats)
    if not messages:
        print('Nothing to export: the transcript holds no messages before '
              'the /share invocation.', file=sys.stderr)
        return 1
    html_content = generate_html(messages, project_dir, title)

    with open(args.output, 'w') as f:
        f.write(html_content)

    print(f"Generated {args.output} with {len(messages)} messages")
    if stats.get('truncated'):
        print(f"  truncated {stats['truncated']} entries at the /share invocation")
    if stats.get('earlier_runs'):
        print(f"  omitted {stats['censored']} entries from "
              f"{stats['earlier_runs']} earlier /share run(s)")
    if stats.get('injected'):
        print(f"  dropped {stats['injected']} harness-injected entries "
              f"(skill bodies, tool notices)")
    if stats.get('export_ids'):
        print(f"  redacted export id(s): {', '.join(stats['export_ids'])}")


if __name__ == '__main__':
    sys.exit(main() or 0)
