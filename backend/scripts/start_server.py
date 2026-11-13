#!/usr/bin/env python3
"""Supervisor entry point: one restart generation inherited by every child worker."""
from __future__ import annotations

import argparse
import os
import secrets
import socket
import sys
import time


def _env_int(name: str, default: int) -> int:
    """读一个正整数环境变量。

    与 ``CWQ_API_WORKERS`` 同一套规矩：**读不到就用默认值**。
    读到了却不是正整数就是配置错误 —— 那必须在启动前就失败，
    而不是让 uvicorn 收到一个空字符串或 0 然后行为异常
    （``--limit-concurrency 0`` 的含义是「拒绝一切请求」，
    那种故障在外部看就是「服务启动了但什么都访问不了」）。

    这些键刻意**不进** ``config.py``：它们是**给 systemd 读的**进程参数，
    不是应用侧配置 —— 与 ``CWQ_API_WORKERS`` 的理由完全一样
    （Python 那边读不到，留一个读不到的配置项比没有更危险）。
    """
    raw = os.environ.get(name)
    if raw is None or raw.strip() == '':
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f'{name} 必须是正整数，实际是 {raw!r}') from exc
    if value <= 0:
        raise ValueError(f'{name} 必须是正整数，实际是 {value}')
    return value


def launch_command(mode, *, host, port, workers, fd=None):
    if not 1 <= workers <= 64:
        raise ValueError('CWQ_API_WORKERS 必须在 1 到 64 之间')
    if fd is not None and mode != 'uvicorn':
        # gunicorn 没有 --fd（它只认 --bind），套接字激活那条路它走不了。
        # 早失败好过起来之后 bind 失败：那时 systemd 看到的是「进程反复退出」，
        # 真实原因埋在日志中段。
        raise ValueError('--fd 只能配 --server uvicorn（gunicorn 不支持 socket 激活）')
    # ---- 护栏参数（2026-10-24 性能审计给 1.6 GB 生产机加的）----
    #
    # --limit-concurrency
    #   **它数两样东西：开着的 socket、在途请求，各自都算名额。** uvicorn 的
    #   判据是 ``len(self.connections) >= limit or len(self.tasks) >= limit``
    #   （h11_impl.py；生产装了 httptools，httptools_impl.py 里是同一行）——
    #   任一份超了就直接回 503。``connection_made`` 一进来
    #   就登记 connection，请求进来又占一个 task，所以**空闲的 keep-alive
    #   连接照样占名额**。上游 nginx 配了
    #   ``keepalive 4``（deploy/nginx/*.conf，2026-11-12 从 32 收到 8，
    #   同一天再收到 4），所以这个上限必须**不低于**那个空闲池，
    #   否则一波突发之后，挂在池里的空闲连接会把正常请求打成 503。
    #
    #   默认 **96**（2026-11-12 从 32 上调）：32 挡不住一次多页发票打印。
    #   打印页里那张 ``<img>`` 是裸请求，浏览器会一次性并发拉全部页
    #   （硬上限 ``MAX_INVOICE_PAGES = 200``；生产实测同一秒最多 26 个）。
    #   每个请求从建立到响应写完都占着一个 socket，而 **upstream 只有一个
    #   server** —— 空闲连接归哪个 worker 由内核决定、会粘住，最坏情况
    #   「16 条空闲 + 50 个在途」会挤在同一个 worker 上，32 个名额直接满，
    #   新连接被回 503（19 字节的 Service Unavailable）。
    #   **保留窗口内（2026-10-31 起）的 21 条 503 全是这种 19 字节的 uvicorn
    #   拒绝** —— 17 条是 ``/api/print/invoices/…`` 的 PNG（11-01 一次 64 页
    #   打印），4 条是 11-08 的 ``/api/books/30/…``（PG 连接槽耗尽顶过上限，
    #   属下游症状）。另有 8 条 92 字节的插件 JSON 503 发生在 10-29，
    #   日志已轮转掉，**现在核不回来**（2026-11-13 重数时发现原文把这两批
    #   并成了「29 条」，像是一整批）。
    #
    #   它是 fd 与内存的安全网，**不承担「保护数据库」的职责** ——
    #   那件事由 ``DB_POOL_SIZE + DB_POOL_MAX_OVERFLOW``（每进程 7）加
    #   ``DB_POOL_TIMEOUT``（5 秒，超时转 503）精确负责。
    #
    #   **2026-11-08 的教训不是「这个值该小」，是「池的上限超过了 PG 的可用槽」。**
    #   当时 2 worker × (5 + 10) = 30，而 cwq 是非超级用户只有 27 个槽 ——
    #   第 28 路并发必然 FATAL。修的是池（5 + 5 = 10/进程），不是这里。
    #   把这里调小反而会与 keepalive 打架：曾经试过 10，等于让空闲连接先
    #   吃掉 10 个名额里的绝大多数。
    #
    #   **注意 MCP 的 SSE 连接会长期占住一个名额**（nginx 侧读超时 360s）。
    #
    # --limit-max-requests（+jitter）
    #   **worker 永不回收，账却越记越多。** 任何慢泄漏（缓存、对象池、
    #   第三方库的碎片）都会让常驻内存单调上升。定期重启 worker 是
    #   最便宜的兜底：jitter 是为了**不要所有 worker 同时重启**
    #   （同时重启 = 那一刻没人应答）。代价是每隔一段时间有一次
    #   单 worker 的短暂换血，nginx 的 keepalive 连接会自动重连。
    #
    # --timeout-graceful-shutdown
    #   **必须有，否则 worker 会被永久卡死在关闭里。**
    #
    #   到了 --limit-max-requests，uvicorn 走**优雅关闭**：停止收新连接，
    #   然后等所有连接自己关完。连接常常关不完 —— 客户端半关了、
    #   socket 接收缓冲里还压着没读走的请求数据、或者干脆有长请求在途 ——
    #   它就会**永远**等下去。
    #
    #   2026-11-08 生产就是这么挂的：两个 worker 先后到点，都卡在
    #   "Waiting for connections to close"（socket 状态 140 个 CLOSE-WAIT），
    #   进程还在、端口还在、systemd 也说 running，但**没有 worker 再应答**，
    #   整个 API 挂死（静态页面照常，接口全部超时）。
    #
    #   为什么 supervisor 不救场：它只在进程**退出**时才换 worker
    #   （keep_subprocess_alive 判的是 is_alive），卡住不退出 = 永远不被换。
    #   那个健康检查也救不了 —— 它 ping 的是子进程里另一个守护线程，
    #   那个线程在事件循环卡住时照样答。
    #
    #   这个超时把「等不到就强退」变成确定的事：超时 → 取消在途任务 →
    #   进程退出 → supervisor 换上新 worker。
    #   30 秒：宁可砍掉一条超长在途请求，也不能让一个 worker 卡在关闭里
    #   再也起不来（nginx 那边 proxy_read_timeout 是 180s）。
    #
    # --no-access-log
    #   访问日志与 **nginx 的访问日志完全重复** —— 同一批请求记两遍。
    #   uvicorn 这份每请求还要做一次格式化 + 一次写盘，在只有 2 vCPU 的
    #   机器上是白付的固定开销。nginx 那份才是要长期留存的。
    #
    # --timeout-keep-alive 60
    #   与 nginx **upstream** 的 `keepalive_timeout 50s` 对齐
    #   （2026-11-12 补上：nginx 侧此前**根本没有**这条指令，走的是
    #   upstream 模块的默认值 60 秒 —— **与这里正好打平**）。
    #   两边打平时，到点 nginx 认为「这条还能复用」、uvicorn 同时把它关了，
    #   于是复用到一条正在关闭的连接 → nginx 回 502
    #   （`upstream prematurely closed connection`：保留窗口内共 11 次，
    #   其中**真正落成 502 的只有 3 条**；502 一共 160 条，另外 153 条是发版
    #   重启窗口的 `connect() failed`、4 条是 `recv() failed`，都与这条无关）。
    #   **必须让 nginx 先放弃**，所以是 50s vs 60s。
    #   原来这里是 120：nginx 侧当时给的是 65 秒，留着「nginx 认为可以复用、
    #   但后端还攥着」的僵尸连接。
    # 7 = DB_POOL_SIZE(4) + DB_POOL_MAX_OVERFLOW(3)，与 config.py 对齐。
    # 改这个数之前先看上面那段「每 worker 的在途上限必须 ≤ 每 worker 的连接上限」，
    # 并且跑一遍 tests/test_prod_config_guard.py 的连接预算断言。
    max_concurrency = _env_int('CWQ_API_MAX_CONCURRENCY', 96)
    max_requests = _env_int('CWQ_API_MAX_REQUESTS', 2000)
    jitter = _env_int('CWQ_API_MAX_REQUESTS_JITTER', 200)
    graceful_timeout = _env_int('CWQ_API_GRACEFUL_TIMEOUT', 30)
    if mode == 'uvicorn':
        command = [sys.executable, '-m', 'uvicorn', 'app.main:app',
                   '--workers', str(workers), '--timeout-keep-alive', '60',
                   '--limit-concurrency', str(max_concurrency),
                   '--limit-max-requests', str(max_requests),
                   '--limit-max-requests-jitter', str(jitter),
                   '--timeout-graceful-shutdown', str(graceful_timeout),
                   '--no-access-log']
        if fd is None:
            command += ['--host', host, '--port', str(port)]
        else:
            # **给了 fd 就不再带 --host/--port**：监听套接字归 systemd 所有，
            # 进程只管接过来用（uvicorn 的 bind_socket 走 fd 分支，不自己 bind）。
            # 监听地址的**唯一真源**在 socket 单元的 ListenStream 里 ——
            # 进程这边再写一份就成了两处真源，而「写错了一处」的后果是
            # 「服务起来但 nobody 听那个端口」。
            command += ['--fd', str(fd)]
        return command
    # gunicorn 那条路的访问日志**默认就是关的**（不传 --access-logfile 就没有）——
    # 刻意保持原样，不要加 ``--access-logfile -``：nginx 那份已经记了同一批
    # 请求，app 这份记第二遍只是在 2 vCPU 的机器上多花格式化与写盘。
    #
    # --graceful-timeout 与 uvicorn 的 --timeout-graceful-shutdown 是同一件事：
    # **回收 worker 时等不到就强退**。不写出来就只是依赖 gunicorn 的默认值，
    # 而那个默认值将来谁改了就没人知道了。
    return [sys.executable, '-m', 'gunicorn', 'app.main:app', '-k', 'uvicorn.workers.UvicornWorker',
            '--bind', f'{host}:{port}', '--workers', str(workers), '--timeout', '120',
            # **gunicorn 的名字是 --max-requests**，不是 uvicorn 的
            # --limit-max-requests。2026-10-24 那次重写把 uvicorn 的名字照抄
            # 过来了（写成 --limit-requests），gunicorn 认不出就**直接以参数
            # 错误退出** —— 容器起不来，且报错发生在 worker 数生效之前，
            # 所以「Docker 只有 2 个 worker」这类症状从来不会出现。
            # 对照过 lock 里钉的 gunicorn 26.2.0 的 `gunicorn/config.py`。
            '--max-requests', str(max_requests),
            '--max-requests-jitter', str(jitter),
            '--graceful-timeout', str(graceful_timeout)]


def restart_environment(workers):
    env = os.environ.copy()
    # Always replace inherited values; generation represents this supervisor lifetime.
    env.update(CWQ_PLUGIN_GENERATION=secrets.token_hex(32),
               CWQ_PLUGIN_STARTED_AT=str(time.time_ns()), CWQ_PLUGIN_EXPECTED_WORKERS=str(workers))
    return env


def _enable_tcp_nodelay(fd: int) -> None:
    """在继承来的监听套接字上打开 TCP_NODELAY（socket 激活那条路）。

    **为什么需要它**：uvicorn 自己 bind 的时候，uvloop 给每条 accept 出来的
    连接建的是 TCPTransport，而 TCPTransport 的构造里带一句
    ``uv_tcp_nodelay(handle, 1)``（uvloop/handles/tcp.pyx）。走 ``--fd`` 时，
    uvicorn 的 bind_socket() 把地址族写死成 AF_UNIX
    （``socket.fromfd(self.fd, socket.AF_UNIX, socket.SOCK_STREAM)``），
    uvloop 于是建 **UnixTransport** —— 那条路上**没有任何人设 NODELAY**，
    连接的 Nagle 行为就停在「内核默认值」（开着）。

    Linux 的 accept 会从监听套接字**继承** TCP_NODELAY，所以在监听套接字上
    设一次就够了（继承这一点在 Debian 上实测过：listener=1 → accepted=1）。

    **不是 TCP 套接字时静默跳过**（setsockopt 会报错）：那不是我们要管的情况。
    """
    try:
        # 用 os.dup 而不是 socket.socket(fileno=fd)：后者会**接管** fd 的所有权，
        # 关闭 socket 时顺带把 fd 关掉 —— 那个 fd 是 systemd 交给 uvicorn 的，
        # 关掉它服务就起不来了。dup 出来的是同一个套接字（新 fd），
        # 设选项对原 fd 一样生效（socket 选项属于套接字，不属于 fd）。
        sock = socket.socket(fileno=os.dup(fd))
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        finally:
            sock.close()
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--server', choices=['uvicorn', 'gunicorn'], default='uvicorn')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--workers', type=int, default=None)
    parser.add_argument('--fd', type=int, default=None,
                        help='接过来一个已经 listen 的套接字（systemd socket 激活）。'
                             '给了它就不再自己 bind --host/--port。')
    args = parser.parse_args()
    try:
        # 兜底 4：单机 4 核时的合理值。**注意 Docker 那条路目前起不来** ——
        # Dockerfile 的 CMD 走 --server gunicorn，而 gunicorn 在本机 .venv
        # 里没装（只在镜像里由 requirements.lock 装）；这是刻意的，别在本地
        # 补装它。这个兜底值等那条路修好后才有意义。
        workers = args.workers if args.workers is not None else int(os.environ.get('CWQ_API_WORKERS', '4'))
        if args.fd is not None:
            _enable_tcp_nodelay(args.fd)
        command = launch_command(args.server, host=args.host, port=args.port,
                                 workers=workers, fd=args.fd)
    except ValueError as exc:
        parser.error(str(exc))
    os.execvpe(command[0], command, restart_environment(workers))


if __name__ == '__main__':
    main()
