"""Run only this portable copy's loopback services."""
import argparse
import json
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--role', choices=('web', 'gateway'), required=True)
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    state = json.loads((root / 'data' / 'instance.json').read_text(encoding='utf-8'))
    ports = json.loads((root / 'data' / 'ports.json').read_text(encoding='utf-8'))
    if Path(state['root']).resolve() != root:
        raise RuntimeError('Instance belongs to a different directory.')
    from waitress import serve
    if args.role == 'gateway':
        import tutor_gateway
        tutor_gateway.OLLAMA_PORT = ports['ollama']
        inner = tutor_gateway.make_app((root / 'data' / 'api.key').read_bytes().strip())

        def application(environ, start_response):
            if environ.get('PATH_INFO') == '/health' and environ.get('REQUEST_METHOD') == 'GET':
                body = json.dumps({'service': 'english-tutor-gateway', 'status': 'ok',
                                   'instance': state['instance_id']}).encode()
                start_response('200 OK', [('Content-Type', 'application/json'), ('Content-Length', str(len(body)))])
                return [body]
            return inner(environ, start_response)

        serve(application, host='127.0.0.1', port=ports['gateway'], threads=tutor_gateway.HTTP_WORKERS,
              connection_limit=80, max_request_body_size=tutor_gateway.MAX_BODY,
              max_request_header_size=16384, channel_timeout=210)
    else:
        from cidaren.web import app

        @app.get('/bundle/health')
        def bundle_health():
            return {'service': 'cidaren-teacher-console', 'status': 'ok', 'instance': state['instance_id']}

        serve(app, host='127.0.0.1', port=ports['web'], threads=8, connection_limit=60,
              channel_timeout=150)


if __name__ == '__main__':
    main()
