"""socket 激活的端到端冒烟：fd 真的能不能穿过 exec 到达 worker。

**为什么要有这条**：其余用例断言的都是「argv 的形状」（``--fd 3`` 在不在、
号对不对），**没有一条真的把一个监听套接字交给 uvicorn 并等它应答**。
而 socket 激活整套方案的地基就是那一句：systemd 持有的监听套接字，进程
「接过来用」。地基塌了（fd 传丢、worker 拿不到、accept 不出来），
上面所有静态检查都还是绿的 —— 生产上表现为「服务起不来」。

这里做的与 systemd 做的**同一件事**：
    1) 建一个真在监听的 TCP 套接字；
    2) 把它 dup 到 **fd 3**（systemd 的 LISTEN_FDS 约定：第一个套接字固定在 3）；
    3) exec ``uvicorn --fd 3 --workers 2``（多进程：与生产同形）；
    4) 真的请求一次，断言 200。
"""
import os
import signal
import socket
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request

import pytest


APP_SOURCE = textwrap.dedent('''
    async def app(scope, receive, send):
        assert scope['type'] == 'http'
        await send({'type': 'http.response.start', 'status': 200,
                    'headers': [(b'content-type', b'text/plain')]})
        await send({'type': 'http.response.body', 'body': b'ok'})
''')

RUNNER_SOURCE = textwrap.dedent('''
    import os
    import socket
    import sys

    port_file, app_dir = sys.argv[1], sys.argv[2]
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(('127.0.0.1', 0))
    listener.listen(128)
    # systemd 的约定：交给服务的第一个套接字固定在 fd 3。
    os.dup2(listener.fileno(), 3, inheritable=True)
    os.set_inheritable(3, True)
    # 端口写在文件里：先绑再报端口 ⇒ 父进程不会「先挑端口再被抢占」。
    with open(port_file, 'w') as fh:
        fh.write(str(listener.getsockname()[1]))
    os.chdir(app_dir)
    os.execvpe(sys.executable,
               [sys.executable, '-m', 'uvicorn', '--fd', '3', 'smoke_app:app',
                '--workers', '2', '--log-level', 'warning'],
               os.environ)
''')


def test_uvicorn_能用继承来的_fd_真的应答(tmp_path):
    pytest.importorskip('uvicorn')

    app_dir = tmp_path / 'app'
    app_dir.mkdir()
    (app_dir / 'smoke_app.py').write_text(APP_SOURCE)
    port_file = tmp_path / 'port'
    runner = tmp_path / 'runner.py'
    runner.write_text(RUNNER_SOURCE)

    proc = subprocess.Popen(
        [sys.executable, str(runner), str(port_file), str(app_dir)],
        cwd=str(app_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,   # 自己一个进程组 ⇒ 收尾能连 worker 一起收
    )
    try:
        deadline = time.time() + 60
        port = None
        while time.time() < deadline:
            if proc.poll() is not None:
                out = (proc.stdout.read() or b'').decode(errors='replace')
                pytest.fail(f'uvicorn 提前退出（{proc.returncode}）：\n{out}')
            if port_file.exists():
                text = port_file.read_text().strip()
                if text:
                    port = int(text)
                    break
            time.sleep(0.1)
        assert port is not None, 'uvicorn 没报出端口（它没起来？）'

        body = None
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/', timeout=5) as resp:
                    assert resp.status == 200
                    body = resp.read()
                break
            except (urllib.error.URLError, ConnectionError, OSError, AssertionError):
                time.sleep(0.2)
        assert body == b'ok', f'没有拿到应答（body={body!r}）'
    finally:
        # 连 worker 一起收：uvicorn 的父进程被 TERM 后，子进程可能还在。
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
            proc.wait(timeout=15)
