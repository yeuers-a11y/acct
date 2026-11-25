"""邮件通道的**真收发**测试：自己当一次 SMTP 服务器。

**为什么要有这个文件。** 前面的用例把 ``smtplib.SMTP`` 换成了假客户端，于是
**邮件的 MIME 序列化与 SMTP 会话从未真的跑过**。而那恰恰是最容易出问题
的一段：

* 报文头的中文怎么编码（主题行是中文）；
* From 头在真实序列化下长什么样（显示名是中文，地址是 ASCII）；
* Bcc 有没有真的没上线（收件人之间应当互相看不见地址）；
* AUTH 有没有真的按配置走。

假客户端一概验不到：它只接住一个 ``Message`` 对象，**序列化那一步根本没
执行**。所以这里起一个**真的 socket 上的最小 SMTP 服务器**，让应用通过它
把信发出去，然后检查**服务端收到的那串字节**。

服务器只说这套系统用到的那几个动词（EHLO / AUTH / MAIL / RCPT / DATA /
QUIT），不实现 RFC 5321 的其余部分 —— 验证的是**我们的报文对不对**，不是
它是不是一个完整的邮件服务器。
"""
from __future__ import annotations

import base64
import socket
import threading
import time
from email.parser import BytesParser
from email import policy

import pytest

from app.core.config import settings
from app.core.db import SessionLocal
from app.notify import config as notify_config
from app.notify import events as notify_events
from app.notify import mailer


class _SMTP服务器:
    """一个只够用的 SMTP 服务器，跑在 127.0.0.1 的随机端口上。

    ``认证声明`` 用来模拟"服务器只提供本客户端不支持的认证方式" ——
    那与"口令错"是两回事，却很容易被笼统地报成同一个错。
    """

    def __init__(self, 认证声明: list[str] | None = None):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        # **backlog 要给够。** 这个服务器是「并发常驻」的：前一条用例残留的
        # 通知线程、别的用例里的二次验证邮件，都可能**同时**连上来。backlog
        # 就是内核的待接队列长度 —— 排不下的连接会被**直接 RST 掉**（客户端
        # 报 Connection reset by peer，连欢迎语都收不到）。
        # 实测（macOS，10 个客户端同时发起）：backlog=4 时只接住 5 个、
        # 5 个被拒；backlog=128 时 20 个同时来一个不丢。
        # 队列长度只是个上限值，不要在这里省。
        self.sock.listen(128)
        # **accept 必须带超时。**
        #
        # 理由是"把这个服务器掐掉"这件事在两个平台上的行为不一样：
        # Linux 上另一个线程正阻塞在 accept() 时，close(fd) **不会**让那个
        # accept 返回 —— 内核仍然持有 listening socket 的引用，那个 socket
        # 还在 LISTEN、照样接受连接。于是"服务器已经关了"成了一句假话：
        # 应用真把信送到了一个"死人"服务器，断言反而挂掉。
        #
        # macOS 上 close 会真的拆掉 socket 并唤醒 accept，所以本地一直绿、
        # Linux CI 一直红 —— **这不是 flaky，是平台差异**。
        #
        # 改成超时轮询 + 停止标志之后，关停就是真的：accept 定期醒来看到
        # 标志就退出，端口随之释放，连接被拒。
        self.sock.settimeout(0.1)
        self.port = self.sock.getsockname()[1]
        self.认证声明 = ["PLAIN"] if 认证声明 is None else 认证声明

        self.mail_from = ""
        self.rcpts: list[str] = []
        self.auth: tuple[str, str] | None = None
        self.data = b""
        self.收到 = threading.Event()
        #: 一共接过几条连接。**失败时要报它** —— 「一个连接都没接到」
        #: 与「接到了但没收到 DATA」指向的方向完全不同。
        self.接入数 = 0

        self._停 = threading.Event()
        self._连接们: set[socket.socket] = set()
        self._锁 = threading.Lock()
        #: 服务端看到的东西（接到谁、说了什么）。**只在失败时用** ——
        #: 但正因为平时不打印，它才能一直开着。
        self._轨迹: list[str] = []
        self._线程 = threading.Thread(target=self._跑, daemon=True)
        self._线程.start()

    # ------------------------------------------------------------- 轨迹
    def _记(self, 条: str) -> None:
        """记一条「服务端看到的东西」。

        **只留最后 40 条。** 轨迹是给失败时看的，而失败时进程可能已经
        跑了几百条 —— 不限量的话，报错信息会变成一堵墙，真正有用的那
        一行（最后收到什么）被埋在下面。

        **AUTH 的载荷必须打码。** ``AUTH PLAIN <base64>`` 的载荷解出来就是
        ``\\0user\\0password`` —— 原样打进 pytest 的输出，等于把**口令**
        写进 CI 日志。轨迹只用来定位，所以这里只留方法名。
        """
        条 = 条.replace("\r", " ").replace("\n", " ")
        if 条.startswith("收到命令 "):
            命令 = 条[len("收到命令 "):].strip("'\"")
            if 命令.upper().startswith("AUTH"):
                方法 = 命令.split(" ")[1] if " " in 命令 else "?"
                条 = "收到命令 'AUTH %s <载荷已打码>'" % 方法
        self._轨迹.append(条)
        if len(self._轨迹) > 40:
            del self._轨迹[:-40]

    # ------------------------------------------------------------- 关停
    def 关闭(self) -> None:
        """真把这个服务器关掉：端口不再接受连接。

        **不能只 close(fd)。** 见 ``__init__`` 里关于 accept 超时的说明 ——
        Linux 上 close 一个正被 accept 阻塞的 listening socket 并不会让那个
        accept 返回，socket 还在 LISTEN，"关了"是假的。所以这里先把停止
        标志立起来，**再等 accept 线程自己退出**，最后才关 fd。

        顺序不能反：先 close 再等，accept 线程会先撞上 fd 已关的 OSError，
        而 Linux 上那把「关掉但还持有引用」的锁会让端口在 join 之后仍然
        LISTEN 一小会儿 —— 于是「服务器已经关了」又是假的。
        """
        self._停.set()
        if self._线程.is_alive():
            self._线程.join(timeout=3.0)
        try:
            self.sock.close()
        except OSError:
            pass
        with self._锁:
            连接们 = list(self._连接们)
            self._连接们.clear()
        for 连接 in 连接们:
            try:
                连接.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                连接.close()
            except OSError:
                pass

    def 等端口关死(self, 超时=5.0) -> None:
        """等到这个端口**真的**不再接受连接为止。

        close(fd) 之后内核可能还短暂地留着那个 socket（正在退出的 accept
        还持有引用），那一小段时间里连接仍会被接受。直接接着发信就会撞上
        那个窗口，于是"服务器已经关了"又是假的。这里主动连一下，
        **明确被拒**才算真关。
        """
        截止 = time.monotonic() + 超时
        while time.monotonic() < 截止:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.3):
                    pass
            except ConnectionRefusedError:
                return                       # 明确拒了 —— 端口真的空了
            except OSError:
                pass                         # 连不上但不是"拒"，继续等
            time.sleep(0.05)
        raise AssertionError(f"端口 {self.port} 还在接受连接，服务器没关掉")

    # ------------------------------------------------------------- 协议
    def _跑(self):
        """**一直 accept 到关停为止，每条连接各开一个线程服务。**

        为什么不能「accept 一条就 break」—— 那样这个假服务器就是**一次性的**：
        第一条连接 served 完，线程就退出了，而监听 socket 还在 LISTEN。
        于是**后到的客户端照样连得上（内核把它放进 accept 队列），
        却没有人服务它**：它连欢迎语都收不到，一直等到自己的 socket 超时。

        这在真实邮件服务器上不存在（一个 MTA 同时服务很多条连接），
        所以它纯粹是**测试脚手架自己的缺陷**：只要有第二个客户端连上来
        （残留的通知线程、别的用例的二次验证邮件线程、端口被系统回收后
        复用……），真正要验的那封通知就会被悄悄吃掉，用例最后只能报一句
        「服务端没有收到任何邮件」—— 症状与根因隔着十万八千里。

        为什么每条连接要单独一个线程：一条连接卡住（对端连上却迟迟不说话）
        不能把整个服务器拖住 —— 真 MTA 也是这样。
        """
        while not self._停.is_set():
            try:
                conn, addr = self.sock.accept()
            except socket.timeout:
                continue
            except OSError as exc:
                # 监听 socket 真关了才退出。**别的 OSError 不能把服务器打死** ——
                # 比如对端连上又立刻断开，内核可能让 accept 报 ECONNABORTED。
                # 一旦在这里 return，服务器就成了「还在 LISTEN 但没人服务」的
                # 僵尸：后来的客户端连得上、收不到任何东西。
                if self._停.is_set():
                    return
                self._记("accept 出错（继续服务）：%r" % (exc,))
                # 别在这儿空转：accept 连续报错时这会变成一个烧 CPU 的忙循环，
                # 而且会把测试进程拖慢 —— 慢了就更容易撞上那些超时型偶发。
                time.sleep(0.01)
                continue
            self._记("接到一条连接 %r" % (addr,))
            self.接入数 += 1
            with self._锁:
                self._连接们.add(conn)
            threading.Thread(target=self._服务一条, args=(conn,), daemon=True).start()

    def _服务一条(self, conn):
        with conn:
            try:
                self._会话(conn)
            except OSError:
                # 客户端挂断（或者关停时我们自己掐断了这条连接）都会走到这里。
                # 这不是错误，是一次对话正常结束 —— 但它不能以「未处理的线程异常」
                # 冒出去：pytest 会把它报成 PytestUnhandledThreadExceptionWarning，
                # 而哪天有人给 pytest 加了 -W error，它就变成一条与被测逻辑毫无
                # 关系的红灯。
                return
            finally:
                with self._锁:
                    self._连接们.discard(conn)

    def _会话(self, conn):
        conn.settimeout(30)
        f = conn.makefile("rb")
        w = conn.makefile("wb")
        # 这一次会话自己的状态：**只有真的收到 DATA 的那次会话**才写进
        # self.* —— 否则一个只是连上来又走开的客户端会把断言要看的
        # 收件人列表、认证账号改掉。
        会话 = {"mail_from": "", "rcpts": [], "auth": None, "data": b""}
        w.write(b"220 cwq-test ESMTP\r\n")
        w.flush()
        while True:
            line = f.readline()
            if not line:
                return
            命令 = line.decode("utf-8", "replace").rstrip("\r\n")
            大写 = 命令.upper()
            self._记("收到命令 %r" % (命令,))
            if 大写.startswith("EHLO") or 大写.startswith("HELO"):
                # **不** advertise SIZE：smtplib 看到它就会在 MAIL FROM
                # 上带 size= 参数，那与本文件要验的东西无关。
                #
                # **也不** advertise STARTTLS：于是配成「587 + STARTTLS」
                # 的管理员会真的撞上 smtplib 的 SMTPNotSupportedError
                # —— 那是最常见的误配，报错必须指向那个方向。
                w.write(b"250-cwq-test\r\n")
                if self.认证声明:
                    w.write(f"250 AUTH {' '.join(self.认证声明)}\r\n".encode())
                else:
                    w.write(b"250 HELP\r\n")
            elif 大写.startswith("AUTH PLAIN"):
                片段 = 命令.split(" ", 2)
                负载 = 片段[2] if len(片段) > 2 else ""
                if not 负载:
                    # 客户端要挑战式认证：先回 334 再读它的载荷。
                    # **必须 flush** —— 不 flush 的话这个 334 卡在写缓冲里，
                    # 对端永远收不到，而我们在下面阻塞着读它的下一行：两边
                    # 互等，30 秒读超时之后才收场。
                    w.write(b"334 \r\n")
                    w.flush()
                    负载 = f.readline().decode("ascii", "replace").strip()
                try:
                    解 = base64.b64decode(负载).decode("utf-8", "replace")
                except Exception:  # noqa: BLE001
                    w.write(b"535 5.7.8 bad base64\r\n")
                    w.flush()
                    continue
                # PLAIN 的载荷是 \0user\0password
                段 = 解.split("\x00")
                会话["auth"] = (段[1] if len(段) > 1 else "", 段[2] if len(段) > 2 else "")
                w.write(b"235 2.7.0 Authentication successful\r\n")
            elif 大写.startswith("MAIL FROM"):
                会话["mail_from"] = 命令.split(":", 1)[-1].strip().strip("<>")
                w.write(b"250 2.1.0 Ok\r\n")
            elif 大写.startswith("RCPT TO"):
                会话["rcpts"].append(命令.split(":", 1)[-1].strip().strip("<>"))
                w.write(b"250 2.1.5 Ok\r\n")
            elif 大写.startswith("DATA"):
                w.write(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                w.flush()
                块 = []
                while True:
                    数据行 = f.readline()
                    if not 数据行:
                        break
                    if 数据行 == b".\r\n":
                        break
                    if 数据行.startswith(b".."):
                        数据行 = 数据行[1:]
                    块.append(数据行)
                会话["data"] = b"".join(块)
                w.write(b"250 2.0.0 Ok: queued\r\n")
                # **这一次的会话才是用例要断言的那一次** —— 现在才写进 self.*。
                # 只连上来又走开的客户端不该改掉断言要看的东西。
                #
                # **先到先得**：只认**第一封**收到的信。第二封（别的客户端、
                # 残留的通知线程……）不能覆盖它 —— 否则 ``等一封`` 醒来时读到的
                # 字节与 ``解析`` 解析的字节可能不是同一封，断言就成了在比
                # 两封不同的信。这里把「发布」放在锁里一次性做完。
                with self._锁:
                    if not self.收到.is_set():
                        self.mail_from = 会话["mail_from"]
                        self.rcpts = list(会话["rcpts"])
                        self.auth = 会话["auth"]
                        self.data = 会话["data"]
                        self.收到.set()
            elif 大写.startswith("RSET") or 大写.startswith("NOOP"):
                w.write(b"250 2.0.0 Ok\r\n")
            elif 大写.startswith("QUIT"):
                w.write(b"221 2.0.0 Bye\r\n")
                w.flush()
                return
            else:
                w.write(b"502 5.5.1 Command not implemented\r\n")
            w.flush()

    def 等一封(self, 超时=30.0) -> bytes:
        """等到服务端收到一封邮件。

        **失败时要说清「服务端到底收到什么」。** 这条断言过去只写一句
        「超时：服务端没有收到任何邮件」，于是「客户端根本没连上」与
        「连上了但没说完」这两件事长得一模一样，排查时只能靠猜。现在
        把接过的连接数与服务端看到的命令一并报出来 —— 方向立刻就分开了。

        **为什么等 30 秒而不是 15。** 应用那边 socket 超时是 10 秒
        （见 ``_配好通知`` 里配的 ``timeout_seconds``），而通知是**异步
        发**的：登录请求返回之后，守护线程才去开连接、走 SMTP 会话。
        15 秒只比那 10 秒多留 5 秒的余量 —— 机器满载时线程起步慢一点
        （等连接池、等查询），这 5 秒就没了，于是**明明会发出去的信被
        判成「没收到」**。当初那两趟偶发失败里，应用侧那条
        `通知发送失败（已忽略…）` 的警告一次都没出现，正是这个形状：
        信不是发失败了，是压根还没轮到它发。
        """
        assert self.收到.wait(超时), (
            "超时：服务端没有收到任何邮件"
            f"（这期间接过 {self.接入数} 条连接；服务端看到的：{self._轨迹 or '无'}）")
        return self.data

    def 解析(self) -> "email.message.Message":
        return BytesParser(policy=policy.default).parsebytes(self.data)


@pytest.fixture
def smtp服务器():
    服务器 = _SMTP服务器()
    yield 服务器
    服务器.关闭()


@pytest.fixture(autouse=True)
def _收尾清掉通知配置(client, auth):
    """每个用例结束后把通知配置清回「什么都没配」。

    **为什么这个文件需要它。** ``sys_setting`` 里的行是**跨用例存活**的：
    接口里 ``db.commit()`` 提交了，测试夹具的 rollback 只回滚它自己那个
    会话里未提交的改动。所以本文件里配过的 SMTP（连着一个用完就掐掉的
    端口）会留给后面跑的用例 —— 而那些用例看到的配置指向一个死端口，
    「发不出去」就成了它们的常态，测出来的东西不对。

    这不是洁癖：它正是「配置是全局的」这件事在测试里的表现。
    """
    yield
    client.put("/api/system/notify", headers=auth, json={
        "host": "", "username": "", "from_address": "",
        "recipients": "", "enabled": True, "clear_password": True,
    })


def _配好通知(client, auth, 端口: int, 收件人="ops@x.com,boss@x.com"):
    r = client.put("/api/system/notify", headers=auth, json={
        "host": "127.0.0.1", "port": 端口, "username": "notice@x.com",
        "password": "smtp-secret", "from_address": "notice@x.com",
        "recipients": 收件人, "use_ssl": False, "use_tls": False,
        "timeout_seconds": 10,
    })
    assert r.status_code == 200, r.text


def _打到硬锁并验明(client, db, user):
    """把账号打到硬锁，并**验明它真的锁上了**。

    **为什么不能只等邮件。** 这个文件过去的失败信息只有一句
    「超时：服务端没有收到任何邮件」—— 而「锁定压根没触发」（登录被节流、
    账号已锁着、请求本身出了错）与「信发不出去」长得一模一样，
    排查时只能靠猜。这两件事的修法完全不同，混在一起就没法收敛。

    所以这里把触发这一段**先验实**：硬锁发生了，`ACCOUNT_LOCKED` 事件
    才可能发出去（见 ``api/auth.py``：只有硬锁才发通知）。事件没触发时
    直接把原因摆出来，别让用例替 SMTP 服务器背锅。
    """
    from app.core import lockout
    from tests.auth_helpers import 打到硬锁

    打到硬锁(client, db, user.username, password="错三次")
    db.refresh(user)
    # **要验的是「硬锁」，不是「锁上了」。** 递增延迟那一轮**也**会写
    # ``locked_until``（只是写的是几秒而不是几分钟）—— 所以单看
    # ``locked_until is not None`` 分不出硬锁与延迟轮，而**只有硬锁才发
    # 通知**（见 ``api/auth.py``）。锁的是延迟轮的话，压根不会有邮件，
    # 用例却会把账算到 SMTP 服务器头上。
    assert lockout.delay_state(user)["hard_locked"], (
        "账号没有进入硬锁 —— 通知事件压根没触发，"
        "别去怪 SMTP 服务器（这次登录多半被节流、账号已锁着，或请求本身出了错）")


def test_真的把信发出去而且服务端收到的是合规报文(smtp服务器, client, admin_user, auth, db):
    """**整条链路**：登录失败 → 触发锁定 → 真的 SMTP 会话 → 服务端收到字节。

    这条用例的每一步都是真的：真的 socket、真的 AUTH、真的 MIME 序列化。
    假客户端验不到的那些（中文主题的编码、From 头的形态）在这里全都验得到。
    """
    _配好通知(client, auth, smtp服务器.port)

    # **只有硬锁才发通知**（审查报告安全域 P2-4）：递增延迟只有几秒，
    # 每次撞库口令都发一封的话，收件箱会被刷爆 —— 而收件箱是**通知通道本身**。
    _打到硬锁并验明(client, db, admin_user)

    原始 = smtp服务器.等一封()
    assert 原始, "服务端一字节都没收到"

    信 = smtp服务器.解析()
    assert 信["Subject"].startswith("账号锁定"), f"主题不对：{信['Subject']!r}"
    assert admin_user.username in 信["Subject"]

    # From：显示名是中文，地址是 ASCII。**这是 compat32 序列化最容易搞坏
    # 的一处** —— 把整个 "名字 <地址>" 塞进一个编码字里，地址就看不见了，
    # 而不少 MTA 会因此拒收（"invalid sender"）。
    发件人 = str(信["From"])
    assert "notice@x.com" in 发件人, f"From 里读不出地址：{发件人!r}"
    assert 发件人.rstrip().endswith(">"), f"From 的地址必须裸着出现：{发件人!r}"

    # AUTH 真的按配置走了
    assert smtp服务器.auth == ("notice@x.com", "smtp-secret"), \
        f"认证用的不是配置的账号：{smtp服务器.auth}"

    # 正文：中文没乱码
    正文 = 信.get_content()
    assert "锁定" in 正文 and admin_user.username in 正文
    # 正文里不该有凭据
    assert "smtp-secret" not in 正文


def test_别的客户端先连上来时通知照样发得出去(smtp服务器, client, admin_user, auth, db):
    """**这个假 SMTP 服务器不能是「一次性的」。**

    真实邮件服务器同时服务很多条连接；可这个假服务器以前是 accept 一条就
    退出（服务完那一条，线程就没了，监听 socket 却还在 LISTEN）。于是
    **任何一个先连上来的客户端都会把真正要验的那封通知吃掉** ——
    后到的客户端照样连得上（内核把它放进 accept 队列），却没人服务它，
    它连欢迎语都收不到。

    谁会先连上来？残留的通知线程、别的用例留下的二次验证邮件线程、端口
    被系统回收后复用……在整套件里跑的时候这类客户端是**会出现**的，
    而症状只表现为一句「超时：服务端没有收到任何邮件」—— 与根因隔着
    十万八千里（本文件偶发失败查了很久才落到这里）。

    这里把那个抢先的客户端摆出来：一个连上之后**什么都不说**的连接。
    它足以让单线程的服务器卡在自己的读超时里，真通知只能干等到自己的
    socket 超时（10 秒），而服务端一个 DATA 都没收到。
    """
    _配好通知(client, auth, smtp服务器.port)

    # 抢在通知之前连上来，并且什么都不说。
    抢位的 = socket.create_connection(("127.0.0.1", smtp服务器.port), timeout=5)
    time.sleep(0.3)          # 让服务器先把这条连接 accept 掉

    try:
        _打到硬锁并验明(client, db, admin_user)

        原始 = smtp服务器.等一封()
        assert 原始, "服务端一字节都没收到"
        信 = smtp服务器.解析()
        assert 信["Subject"].startswith("账号锁定"), f"主题不对：{信['Subject']!r}"
    finally:
        try:
            抢位的.close()
        except OSError:
            pass


def test_整封信必须是7位的(smtp服务器, client, admin_user, auth, db):
    """**整封报文不能含裸的非 ASCII 字节。**

    主题行与 From 的显示名是 RFC 2047 编码字（那是 7 位的），正文也一样 ——
    所以整封信应当是纯 ASCII。这样它才能被**任何**服务器原样传输。

    为什么要在意：默认的 8bit 传输要求收信那端支持 8BITMIME 扩展。不支持的
    老网关会把它转成乱码 —— 而这封信的内容是一句告警，收到的是「?????」，
    等于**告警到了、但没人读得懂**。那种失效比"没收到"还难查：信确实躺在
    收件箱里。
    """
    _配好通知(client, auth, smtp服务器.port)

    # **只有硬锁才发通知**（审查报告安全域 P2-4）：递增延迟只有几秒，
    # 每次撞库口令都发一封的话，收件箱会被刷爆 —— 而收件箱是**通知通道本身**。
    _打到硬锁并验明(client, db, admin_user)

    原始 = smtp服务器.等一封()
    非ASCII = [b for b in 原始 if b >= 128]
    assert not 非ASCII, f"报文里有 {len(非ASCII)} 个裸的非 ASCII 字节"
    assert b"Content-Transfer-Encoding: quoted-printable" in 原始 or \
        b"Content-Transfer-Encoding: 7bit" in 原始, \
        "报文的传输编码不是 7 位安全的"


def test_多个收件人时信封有全部地址而报文里没有别人的地址(smtp服务器, client, admin_user, auth, db):
    """**收件人之间互相看不见地址** —— 这条在真实报文上验。

    信封（RCPT TO）里要有全部收件人，否则第二个人收不到；报文里（头与正文）
    不能出现别人的地址，否则就是隐私泄露。
    """
    _配好通知(client, auth, smtp服务器.port, 收件人="ops@x.com,boss@x.com")

    # **只有硬锁才发通知**（审查报告安全域 P2-4）：递增延迟只有几秒，
    # 每次撞库口令都发一封的话，收件箱会被刷爆 —— 而收件箱是**通知通道本身**。
    _打到硬锁并验明(client, db, admin_user)

    原始 = smtp服务器.等一封()
    信 = smtp服务器.解析()

    assert sorted(smtp服务器.rcpts) == ["boss@x.com", "ops@x.com"], \
        f"信封里的收件人不全：{smtp服务器.rcpts}"
    assert "boss@x.com" not in str(信["To"]), \
        f"To 头里露出了另一个收件人：{信['To']!r}"
    assert "boss@x.com" not in 原始.decode("utf-8", "replace"), \
        "报文里出现了别的收件人地址"
    assert "Bcc" not in 信, "Bcc 头上了线 —— 收件人名单等于公布出去了"


def test_发不出去时登录流程照常_不抛异常也不卡住(smtp服务器, client, admin_user, auth):
    """SMTP 服务器不在的时候，**登录必须照常失败、且是那个失败**。

    这条是"通知是旁路"的最后一层验证：前面几次都是在真服务器活着的时候
    验的；现在把服务器掐了，登录路径不能变成 500、也不能卡住。

    **「掐掉」必须是真的掐掉。** 这里踩过一个平台差异的坑：原来只
    close 了监听 socket 的 fd，而 Linux 上另一个线程正阻塞在 accept()
    时，close 不会让那个 accept 返回 —— 内核仍持有 listening socket 的
    引用，socket 还在 LISTEN、照样收连接。于是"服务器已经关了"是句假话：
    应用真把信送到了这个"死人"服务器，断言反而挂掉；macOS 上 close 会
    拆掉 socket，所以本地一直绿、Linux CI 一直红。**这不是 flaky。**
    """
    端口 = smtp服务器.port
    smtp服务器.关闭()
    smtp服务器.等端口关死()      # 端口真的空了才算数

    _配好通知(client, auth, 端口)

    凭据 = {"username": admin_user.username, "password": "错三次"}
    for _ in range(settings.login_max_failures):
        响应 = client.post("/api/auth/login", json=凭据)
        # 阈值内是 401，达阈值那一次起进入**递增延迟**（429）——
        # 两种都是「这次登录没成」，SMTP 挂不挂都该是这两种之一。
        assert 响应.status_code in (401, 429), (
            f"登录的失败形态变了：{响应.status_code}")

    # **正面断言「确实试了、也确实失败了」。**
    # 只断言"没收到信"是不够的 —— 投递压根没触发过时它同样成立，
    # 等于什么都没验。所以这里先证明连不上（SMTP 服务器真的不在了），
    # 再证明投递被尝试过且失败被吞掉。
    with SessionLocal() as s:
        配置 = notify_config.smtp_config(s)
    with pytest.raises(mailer.MailError) as 失败:
        mailer.send_mail(配置, ["ops@x.com"], "标题", "正文")
    assert "连不上" in str(失败.value), f"失败原因不是连不上：{失败.value}"
    assert notify_events.dispatch("ACCOUNT_LOCKED", "标题", "正文") is False, \
        "服务器都不在了，投递居然报成功"

    # 后台线程那次投递也不能把主流程带崩，更不能有信落地
    time.sleep(0.5)
    assert smtp服务器.收到.is_set() is False, "服务器都掐了还收到了信？"


def test_服务器不支持STARTTLS时给出可操作的提示(smtp服务器, client, auth):
    """**最常见的误配**：端口选 587、加密选 STARTTLS，而服务器要的是 465。

    服务器不会报错，它只是说"没有这个扩展" —— 而这句话被笼统地报成
    "拒绝连接"的话，管理员会去查防火墙与口令，方向全错。所以报错必须
    直接指向「端口 ↔ 加密方式」的对应关系。
    """
    r = client.put("/api/system/notify", headers=auth, json={
        "host": "127.0.0.1", "port": smtp服务器.port, "username": "", "password": "",
        "from_address": "noreply@x.com", "recipients": "ops@x.com",
        "use_ssl": False, "use_tls": True, "timeout_seconds": 5,
    })
    assert r.status_code == 200, r.text

    响应 = client.post("/api/system/notify/test", headers=auth)
    assert 响应.status_code == 400, 响应.text
    文案 = 响应.json()["detail"]
    assert "STARTTLS" in 文案, f"没点出是 STARTTLS 的问题：{文案}"
    assert "465" in 文案 and "587" in 文案 and "25" in 文案, \
        f"没给出端口与加密方式的对应关系：{文案}"


def test_认证方式不兼容时报错要说清方向(client, auth):
    """服务器只提供本客户端不支持的认证方式 —— 与「口令错」是两回事。

    两者都被笼统地报成"认证失败"的话，管理员会去反复改口令（而口令是对的），
    真正要改的是服务器端或换客户端。报错里必须带上服务器声明了哪些方式。
    """
    服务器 = _SMTP服务器(认证声明=["GSSAPI"])
    try:
        r = client.put("/api/system/notify", headers=auth, json={
            "host": "127.0.0.1", "port": 服务器.port,
            "username": "notice@x.com", "password": "pw",
            "from_address": "notice@x.com", "recipients": "ops@x.com",
            "use_ssl": False, "use_tls": False, "timeout_seconds": 5,
        })
        assert r.status_code == 200, r.text

        响应 = client.post("/api/system/notify/test", headers=auth)
        assert 响应.status_code == 400, 响应.text
        文案 = 响应.json()["detail"]
        assert "GSSAPI" in 文案, f"报错里没有服务器声明的认证方式：{文案}"
        assert "PLAIN" in 文案, f"报错里没有本客户端支持的方式：{文案}"
    finally:
        服务器.关闭()
