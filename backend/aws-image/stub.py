"""Stands in for OpenAI (chat completions, also streamed) and Gemini (text and pictures).

A request whose text holds CASE-<name>-<run> follows SCRIPTS[<name>]: one (seconds to wait, answer) per attempt,
the last one again when they run out, counted per run. Everything else is answered at once.
"""
import base64
import io
import json
import re
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

NEVER = (200, 'ok')
FALLBACK = ('gemini-2.5-flash', 'gemini-2.5-flash-image')   # settings.py: GEMINI_*_MODEL_FALLBACK
SCRIPTS = {
    # search and report text: 15 s per attempt, 2 attempts
    'normal': [(3, 'ok')],
    'slow': [(14, 'ok')],
    'retry': [NEVER, (14, 'ok')],
    'dead': [NEVER],
    'worst': [NEVER, (14.5, 404), NEVER, (14.5, 'ok')],       # attempts 3 and 4 go to the fallback model
    # report picture: 45 s per attempt, 2 attempts
    'pnormal': [(12, 'ok')],
    'pslow': [(44, 'ok')],
    'pretry': [NEVER, (44, 'ok')],
    'pdead': [NEVER],
    'pworst': [NEVER, (44, 'empty'), NEVER, (44, 'ok')],
    # search, streamed: an error before the first word starts the unstreamed call
    'error': [(4, 500)] * 3 + [NEVER, (14, 'ok')],
}
AXES = {'program': 'Museum', 'style': 'Brutalist', 'material': 'concrete', 'location_country': 'Japan'}
buffer = io.BytesIO()
Image.effect_noise((1344, 768), 90).convert('RGB').save(buffer, 'PNG')
PICTURE = base64.b64encode(buffer.getvalue()).decode()
attempts, lock = Counter(), threading.Lock()


def words(body, prompt):
    """The model's answer to the prompt, in the shape the caller asked for."""
    if 'architectural expert' in prompt:   # apps/works: is this photo architecture?
        return json.dumps({'is_architectural': True, 'atmosphere': 'calm', 'confidence': 0.9})
    if '2-word-or-less' in prompt:
        return 'Concrete Museum'
    schema = body.get('response_format', {}).get('json_schema', {}).get('schema')
    if schema or body.get('response_format'):
        axes = schema['properties']['filters']['properties'] if schema else AXES
        axes = {k: AXES.get(k) for k in axes}
        return json.dumps({
            'filters': axes, 'filter_delta': {'set': dict.fromkeys(axes), 'remove': []}, 'image_focus': None,
            'filter_priority': ['style', 'program'], 'probe_needed': False, 'reply': '콘크리트 미술관을 찾았어요.',
            'probe_question': None, 'visual_description': 'A concrete museum.', 'confidence_score': .9, 'system_action': None})
    block = {'persona_type': '콘크리트 산책자', 'one_liner': '한 줄', 'pattern_paragraph': '문단', 'description': '설명'}
    return json.dumps({'ko': block, 'en': block, 'dominant_programs': ['Museum'], 'dominant_styles': ['Brutalist'],
                       'dominant_materials': ['concrete']}, ensure_ascii=False)


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def send(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers['Content-Length'])).decode()
        body = json.loads(raw)
        case = re.search(r'CASE-(\w+)-(\w+)', raw)
        wait, answer, n = 0.2, 'ok', 0
        if case and '2-word-or-less' not in raw:
            with lock:
                n = attempts[case[0]]
                attempts[case[0]] += 1
            script = SCRIPTS[case[1]]
            wait, answer = script[min(n, len(script) - 1)]
        print(f'{time.strftime("%X")} {self.path} stream={body.get("stream", False)} {case and case[0]} attempt {n + 1}: '
              f'{answer} after {wait} s', flush=True)
        time.sleep(wait)
        try:
            self.answer(body, raw, answer)
        except OSError:   # the caller has given up
            pass

    def answer(self, body, prompt, answer):
        if isinstance(answer, int):
            return self.send(answer, {'error': {'code': answer, 'message': 'stub', 'status': 'STUB'}})
        if self.path.startswith('/v1/chat/completions'):
            text, usage = words(body, prompt), {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2}
            common = {'id': 'stub', 'created': 0, 'model': body['model']}
            if not body.get('stream'):
                return self.send(200, common | {'object': 'chat.completion', 'usage': usage, 'choices': [
                    {'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': text}}]})
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Connection', 'close')
            self.end_headers()
            pieces = [text[i:i + 40] for i in range(0, len(text), 40)]
            for k, piece in enumerate([*pieces, None]):
                chunk = common | {'object': 'chat.completion.chunk', 'usage': None if piece else usage, 'choices': [
                    {'index': 0, 'finish_reason': None, 'delta': {'content': piece}}] if piece else []}
                self.wfile.write(f'data: {json.dumps(chunk)}\n\n'.encode())
                self.wfile.flush()
                time.sleep(.05)
            self.wfile.write(b'data: [DONE]\n\n')
            self.close_connection = True
            return
        if answer == 'empty':
            parts = []
        elif 'IMAGE' in body.get('generationConfig', {}).get('responseModalities', []):
            parts = [{'inlineData': {'mimeType': 'image/png', 'data': PICTURE}}]
        else:
            parts = [{'text': words(body, prompt)}]
        self.send(200, {'candidates': [{'content': {'role': 'model', 'parts': parts}, 'finishReason': 'STOP', 'index': 0}],
                        'usageMetadata': {'promptTokenCount': 1, 'candidatesTokenCount': 1, 'totalTokenCount': 2}})


ThreadingHTTPServer(('0.0.0.0', 9000), Handler).serve_forever()
