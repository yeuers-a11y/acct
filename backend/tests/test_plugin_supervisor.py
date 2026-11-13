import importlib.util
from pathlib import Path
import socket
import pytest

spec = importlib.util.spec_from_file_location('cwq_plugin_supervisor', Path(__file__).parents[1] / 'scripts/start_server.py')
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


def test_supervisor_creates_one_fresh_shared_generation(monkeypatch):
    monkeypatch.setenv('CWQ_PLUGIN_GENERATION', 'inherited-old-value')
    first = launcher.restart_environment(2)
    second = launcher.restart_environment(2)
    assert len(first['CWQ_PLUGIN_GENERATION']) == 64
    assert first['CWQ_PLUGIN_GENERATION'] != second['CWQ_PLUGIN_GENERATION']
    assert int(second['CWQ_PLUGIN_STARTED_AT']) > int(first['CWQ_PLUGIN_STARTED_AT'])
    assert first['CWQ_PLUGIN_EXPECTED_WORKERS'] == '2'
    assert '--workers' in launcher.launch_command('uvicorn', host='127.0.0.1', port=8000, workers=2)
    assert 'gunicorn' in launcher.launch_command('gunicorn', host='0.0.0.0', port=8000, workers=2)
    for count in (0, -1, 65):
        with pytest.raises(ValueError):
            launcher.launch_command('uvicorn', host='localhost', port=8000, workers=count)


def test_socket_activation_passes_the_inherited_fd_and_drops_host_port():
    """给了 --fd 就不再自己 bind：监听地址的真源只有 systemd 那一个。"""
    cmd = launcher.launch_command('uvicorn', host='127.0.0.1', port=8000, workers=2, fd=3)
    assert '--fd' in cmd
    assert cmd[cmd.index('--fd') + 1] == '3'
    assert '--host' not in cmd and '--port' not in cmd
    # gunicorn 没有 --fd（它只认 --bind），那条路必须早失败。
    with pytest.raises(ValueError):
        launcher.launch_command('gunicorn', host='127.0.0.1', port=8000, workers=2, fd=3)


def test_main_hands_the_cli_fd_to_the_launch_command(monkeypatch):
    """unit 里唯一的入口就是 ``--fd 3``，而 main() 是唯一把它交下去的地方。

    只测 ``launch_command`` 不够：把 main() 里的 ``fd=args.fd`` 删掉，
    其它用例**全绿**，而生产上 ExecStart 既没有 ``--host/--port`` 也没把 fd
    交下去 ⇒ uvicorn 回落到自己 bind ``127.0.0.1:8000`` ⇒ 与 systemd 已经
    持有的同一个套接字抢 ⇒ EADDRINUSE ⇒ 服务起不来（正是 socket 激活要消灭
    的那个形态，而且 deploy.sh 的静态检查看不出来 —— argparse 那一行还在）。
    所以这里直接调 main()，把 exec 拦下来看它到底要起什么。

    fd 用一个**真的**监听套接字：main() 在 exec 之前要往它上面设
    TCP_NODELAY（socket 激活那条路必须补这一句），顺带就能断言它。
    """
    seen = {}

    def fake_execvpe(path, argv, env):
        seen['path'], seen['argv'], seen['env'] = path, list(argv), dict(env)

    monkeypatch.setattr(launcher.os, 'execvpe', fake_execvpe)

    listener = socket.socket()
    try:
        listener.bind(('127.0.0.1', 0))
        listener.listen(8)
        fd = listener.fileno()
        monkeypatch.setattr(launcher.sys, 'argv',
                            ['start_server.py', '--server', 'uvicorn', '--fd', str(fd), '--workers', '2'])
        launcher.main()

        argv = seen['argv']
        assert argv[argv.index('--fd') + 1] == str(fd)
        assert '--host' not in argv and '--port' not in argv
        assert argv[argv.index('--workers') + 1] == '2'
        assert seen['env']['CWQ_PLUGIN_EXPECTED_WORKERS'] == '2'
        # 监听套接字上必须已经打开 TCP_NODELAY —— uvloop 在 UnixTransport
        # 那条路上不设它（见 start_server.py 里 _enable_tcp_nodelay 的注释）。
        # **只看「非 0」**：Linux 返回 1，macOS 返回 4（同一个开关，两种取值）。
        assert listener.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY) != 0
    finally:
        listener.close()


def test_enable_tcp_nodelay_ignores_a_non_tcp_socket():
    """不是 TCP 套接字时静默跳过（setsockopt 会报错，那不是我们要管的情况）。"""
    unix_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        unix_sock.bind('/tmp/cwq-nodelay-probe.sock')
        launcher._enable_tcp_nodelay(unix_sock.fileno())
    finally:
        unix_sock.close()
        Path('/tmp/cwq-nodelay-probe.sock').unlink(missing_ok=True)
