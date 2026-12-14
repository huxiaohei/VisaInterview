"""在 Windows 或 Mac 上一键启动 VisaInterview（给试用的同事用，不是开发用）。

由仓库根目录的 start-windows.bat（Windows）或 start-mac.command（Mac）调用：
    uv run --no-project --python 3.12 scripts/start_app.py

做的事（都装在仓库目录里，不需要管理员权限，不动系统设置）：
  1. 检查模型服务的地址和密钥，没有就问一次，存进 backend/.env
  2. 准备 Node.js 和 PostgreSQL：本机没有就下载免安装版到 .runtime/
  3. 装后端、前端依赖，建库建表
  4. 启动数据库、后端、后台任务进程、前端，打开浏览器
  5. 按 Ctrl+C（或关掉窗口）时全部停掉

只用标准库。日志在 .runtime/logs/。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.request
import webbrowser
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
RUNTIME = ROOT / ".runtime"
LOGS = RUNTIME / "logs"
ENV_FILE = BACKEND / ".env"

IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"
# 能自己下载免安装版运行环境的系统
PORTABLE = IS_WINDOWS or IS_MAC
EXE = ".exe" if IS_WINDOWS else ""

DB_PORT = 54321
BACKEND_PORT = 8000
FRONTEND_PORT = 5173
DB_USER = "visainterview"
DB_NAME = "visainterview"
APP_URL = f"http://localhost:{FRONTEND_PORT}"

# 前端的构建工具要求 Node.js 22.12 以上
NODE_MIN = (22, 12)
NODE_VERSION = "22.12.0"
# 校验值：Node.js 的取自官方公布的 SHASUMS256.txt；PostgreSQL 的是从官方地址下载后算出来的。
if IS_WINDOWS:
    NODE_DIR_NAME = f"node-v{NODE_VERSION}-win-x64"
    NODE_ARCHIVE = f"{NODE_DIR_NAME}.zip"
    NODE_SHA256 = "2b8f2256382f97ad51e29ff71f702961af466c4616393f767455501e6aece9b8"
    NODE_BIN = Path(NODE_DIR_NAME)
    PG_ARCHIVE = "postgresql-16.6-1-windows-x64-binaries.zip"
    PG_SHA256 = "6a1bfb6435b13d9563ae481445c70ac2a19846bd8a430b12903b408eec300f9b"
elif platform.machine() == "arm64":
    NODE_DIR_NAME = f"node-v{NODE_VERSION}-darwin-arm64"
    NODE_ARCHIVE = f"{NODE_DIR_NAME}.tar.gz"
    NODE_SHA256 = "293dcc6c2408da21562d135b0412525e381bb6fe150d688edb58fe850d0f3e13"
    NODE_BIN = Path(NODE_DIR_NAME) / "bin"
    PG_ARCHIVE = "postgresql-16.6-1-osx-binaries.zip"
    PG_SHA256 = "c9908c544dbfee8cdf28fd4fc64a44940c4aeaec0052efc3a20d45909c5a4821"
else:
    NODE_DIR_NAME = f"node-v{NODE_VERSION}-darwin-x64"
    NODE_ARCHIVE = f"{NODE_DIR_NAME}.tar.gz"
    NODE_SHA256 = "52bc25dd026db7247c3c00439afdb83e95087248267f02d6c1a7250d1f896173"
    NODE_BIN = Path(NODE_DIR_NAME) / "bin"
    PG_ARCHIVE = "postgresql-16.6-1-osx-binaries.zip"
    PG_SHA256 = "c9908c544dbfee8cdf28fd4fc64a44940c4aeaec0052efc3a20d45909c5a4821"
NODE_URLS = [
    f"https://nodejs.org/dist/v{NODE_VERSION}/{NODE_ARCHIVE}",
    f"https://registry.npmmirror.com/-/binary/node/v{NODE_VERSION}/{NODE_ARCHIVE}",
]
PG_URLS = [f"https://get.enterprisedb.com/postgresql/{PG_ARCHIVE}"]

NPM_MIRROR = "https://registry.npmmirror.com"


class Stop(Exception):
    """启动不下去了。信息是给使用者看的中文。"""


def say(text: str = "") -> None:
    print(text, flush=True)


def step(n: int, total: int, text: str) -> None:
    say(f"\n[{n}/{total}] {text}")


# ---------- 小工具 ----------


def port_open(port: int) -> bool:
    """本机这个端口有没有程序在听。"""
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            continue
    return False


def wait_port(port: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if port_open(port):
            return True
        time.sleep(0.5)
    return False


def run(cmd: list[str], *, cwd: Path, env: dict[str, str], log: str, what: str) -> None:
    """跑一条命令并等它结束，输出写进日志文件；失败就停。"""
    log_path = LOGS / log
    with log_path.open("ab") as out:
        result = subprocess.run(
            cmd, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL
        )
    if result.returncode != 0:
        raise Stop(f"{what}失败。详细信息在 {log_path}")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def download(urls: list[str], dest: Path, sha256: str, what: str) -> None:
    """下载到 dest。几个地址挨个试；下完核对校验值，对不上就不用。"""
    if dest.exists() and sha256_of(dest) == sha256:
        return
    part = dest.with_suffix(dest.suffix + ".part")
    last_error = ""
    for url in urls:
        host = url.split("/")[2]
        say(f"    正在下载{what}（来自 {host}）……")
        try:
            with urllib.request.urlopen(url, timeout=30) as resp, part.open("wb") as out:
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                shown = -1
                while block := resp.read(1 << 20):
                    out.write(block)
                    done += len(block)
                    if total:
                        percent = done * 100 // total
                        if percent // 10 != shown:
                            shown = percent // 10
                            say(f"    {percent}%（{done >> 20} / {total >> 20} MB）")
        except OSError as exc:
            last_error = f"{host}：{exc}"
            part.unlink(missing_ok=True)
            continue
        if sha256_of(part) != sha256:
            last_error = f"{host}：下载的文件校验不对"
            part.unlink(missing_ok=True)
            continue
        part.replace(dest)
        return
    raise Stop(f"下载{what}失败（{last_error}）。请检查网络后再运行一次。")


def unpack(archive: Path, target_parent: Path, top_dir: str) -> Path:
    """把压缩包解到 target_parent 下，返回解出来的顶层目录。先解到临时目录，解完再改名。"""
    target = target_parent / top_dir
    if target.exists():
        return target
    tmp = target_parent / f"{top_dir}.unpacking"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    say("    正在解压……")
    if archive.name.endswith(".tar.gz"):
        with tarfile.open(archive) as tar:
            tar.extractall(tmp, filter="tar")
    elif IS_WINDOWS:
        with zipfile.ZipFile(archive) as z:
            z.extractall(tmp)
    else:
        # Mac 上用系统自带的 ditto 解 zip：Python 的 zipfile 会丢掉"可执行"权限和符号链接，
        # 解出来的程序跑不了。
        result = subprocess.run(
            ["/usr/bin/ditto", "-x", "-k", str(archive), str(tmp)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
        if result.returncode != 0:
            shutil.rmtree(tmp, ignore_errors=True)
            raise Stop(f"解压 {archive.name} 失败。请删掉 {archive} 后再运行一次。")
    move_dir(tmp / top_dir, target)
    shutil.rmtree(tmp, ignore_errors=True)
    return target


def move_dir(src: Path, dest: Path, tries: int = 20, wait: float = 1.5) -> None:
    """把解压好的目录改名到最终位置。

    Windows 上杀毒软件（Defender 等）和搜索索引会在文件刚解出来时打开扫描，这时改名会报
    "拒绝访问"（WinError 5）。扫描通常几秒就完，所以先等一等再试；一直不行就改成复制过去。
    """
    for attempt in range(tries):
        try:
            src.replace(dest)
            return
        except PermissionError:
            if attempt == 0:
                say("    文件正被杀毒软件或系统检查，稍等一下……")
            time.sleep(wait)
    say("    改名一直被拒绝，改成复制过去（会慢一些）……")
    try:
        shutil.copytree(src, dest)
    except OSError as exc:
        shutil.rmtree(dest, ignore_errors=True)
        raise Stop(
            f"无法把解压好的文件放到 {dest}（{exc.__class__.__name__}）。"
            "可能是杀毒软件拦住了，请稍等一两分钟再运行一次；还不行请联系负责人。"
        ) from exc


# ---------- 1. 模型服务的地址和密钥 ----------


def read_env_file() -> dict[str, str]:
    values: dict[str, str] = {}
    if not ENV_FILE.exists():
        return values
    for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def ensure_model_config(env: dict[str, str]) -> None:
    """没有地址或密钥就问一次并存进 backend/.env。密钥不打印、不写日志。"""
    file_values = read_env_file()

    def current(name: str) -> str:
        return os.environ.get(name) or file_values.get(name, "")

    to_write: dict[str, str] = {}
    if not current("LLM_BASE_URL"):
        say("    还没有配置模型服务。下面两项由项目负责人提供，只需要填这一次。")
        url = input("    模型服务地址（例如 https://xxx.com）：").strip().rstrip("/")
        if url.endswith("/v1"):
            url = url[: -len("/v1")]
        if not url.startswith("http"):
            raise Stop("地址应该以 http:// 或 https:// 开头。请重新运行再填一次。")
        to_write["LLM_BASE_URL"] = url
    if not current("LLM_KEY"):
        key = input("    密钥（粘贴后按回车）：").strip()
        if not key:
            raise Stop("没有填密钥。请重新运行再填一次。")
        to_write["LLM_KEY"] = key
    if not current("LLM_PROVIDER"):
        to_write["LLM_PROVIDER"] = "anthropic"
    elif current("LLM_PROVIDER") == "fake":
        say("    注意：当前配置的是假模型（LLM_PROVIDER=fake），系统给出的内容都是假的。")

    if to_write:
        old = ENV_FILE.read_text(encoding="utf-8-sig") if ENV_FILE.exists() else ""
        if old and not old.endswith("\n"):
            old += "\n"
        added = "".join(f"{name}={value}\n" for name, value in to_write.items())
        ENV_FILE.write_text(old + added, encoding="utf-8")
        say(f"    已保存到 {ENV_FILE}（这个文件只在本机，不要发给别人）。")
    else:
        say("    已配置。")


# ---------- 2. Node.js ----------


def node_version(node: str) -> tuple[int, int] | None:
    try:
        out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=20).stdout
        major, minor, *_ = out.strip().lstrip("v").split(".")
        return int(major), int(minor)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def ensure_node(env: dict[str, str]) -> None:
    """保证 env 的 PATH 里有够新的 node 和 npm。"""
    system_node = shutil.which("node")
    if system_node and shutil.which("npm"):
        version = node_version(system_node)
        if version and version >= NODE_MIN:
            say(f"    用本机已装的 Node.js {version[0]}.{version[1]}。")
            return
    if not PORTABLE:
        raise Stop(f"需要 Node.js {NODE_MIN[0]}.{NODE_MIN[1]} 以上，请先装好。")
    node_bin = RUNTIME / NODE_BIN
    if not (node_bin / f"node{EXE}").exists():
        archive = RUNTIME / NODE_ARCHIVE
        download(NODE_URLS, archive, NODE_SHA256, " Node.js（约 50 MB）")
        unpack(archive, RUNTIME, NODE_DIR_NAME)
        archive.unlink(missing_ok=True)
    env["PATH"] = f"{node_bin}{os.pathsep}{env['PATH']}"
    say(f"    用免安装版 Node.js {NODE_VERSION}。")


# ---------- 3. 数据库 ----------


class Database:
    """本机的 PostgreSQL。54321 端口上已经有数据库（比如开发用的 docker）就直接用，不归我们管。"""

    def __init__(self, env: dict[str, str]) -> None:
        self.env = env
        self.bin = RUNTIME / "pgsql" / "bin"
        self.data = RUNTIME / "pgdata"
        self.started_by_us = False

    def tool(self, name: str) -> str:
        return str(self.bin / f"{name}{EXE}")

    def ensure_running(self) -> None:
        if port_open(DB_PORT):
            say(f"    {DB_PORT} 端口上已经有数据库在运行，直接使用。")
            return
        if not PORTABLE:
            raise Stop("数据库没有启动。请先在仓库根目录运行 make db。")
        if not (self.bin / f"pg_ctl{EXE}").exists():
            archive = RUNTIME / PG_ARCHIVE
            download(PG_URLS, archive, PG_SHA256, " PostgreSQL（约 300 MB，只下这一次）")
            unpack(archive, RUNTIME, "pgsql")
            archive.unlink(missing_ok=True)
        if not (self.data / "PG_VERSION").exists():
            say("    第一次使用，正在建数据库……")
            shutil.rmtree(self.data, ignore_errors=True)
            # 只在本机监听（PostgreSQL 的默认行为），所以本机连接不设密码。
            run(
                [
                    self.tool("initdb"),
                    "-D",
                    str(self.data),
                    "-U",
                    DB_USER,
                    "-E",
                    "UTF8",
                    "--locale=C",
                    "--auth=trust",
                ],
                cwd=RUNTIME,
                env=self.env,
                log="postgres-init.log",
                what="建数据库",
            )
        say("    正在启动数据库……")
        # 输出只进日志文件，不接管道：数据库进程会一直占着管道，接了会卡住。
        run(
            [
                self.tool("pg_ctl"),
                "-D",
                str(self.data),
                "-l",
                str(LOGS / "postgres.log"),
                "-o",
                f"-p {DB_PORT}",
                "-w",
                "start",
            ],
            cwd=RUNTIME,
            env=self.env,
            log="postgres-ctl.log",
            what="启动数据库",
        )
        self.started_by_us = True
        exists = subprocess.run(
            [
                self.tool("psql"),
                "-h",
                "127.0.0.1",
                "-p",
                str(DB_PORT),
                "-U",
                DB_USER,
                "-d",
                "postgres",
                "-tAc",
                f"select 1 from pg_database where datname = '{DB_NAME}'",
            ],
            capture_output=True,
            text=True,
            env=self.env,
            stdin=subprocess.DEVNULL,
        )
        if exists.stdout.strip() != "1":
            run(
                [
                    self.tool("createdb"),
                    "-h",
                    "127.0.0.1",
                    "-p",
                    str(DB_PORT),
                    "-U",
                    DB_USER,
                    DB_NAME,
                ],
                cwd=RUNTIME,
                env=self.env,
                log="postgres-init.log",
                what="建数据库",
            )

    def stop(self) -> None:
        if not self.started_by_us:
            return
        with (LOGS / "postgres-ctl.log").open("ab") as out:
            subprocess.run(
                [self.tool("pg_ctl"), "-D", str(self.data), "-m", "fast", "-w", "stop"],
                env=self.env,
                stdout=out,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
            )


# ---------- 4. 依赖、建表 ----------


def install_backend(env: dict[str, str]) -> None:
    if not shutil.which("uv"):
        raise Stop(
            "找不到 uv。请用 start-windows.bat 或 start-mac.command 启动，它会先把 uv 装好。"
        )
    run(
        ["uv", "sync", "--no-dev"],
        cwd=BACKEND,
        env=env,
        log="install-backend.log",
        what="安装后端依赖",
    )


def install_frontend(env: dict[str, str]) -> None:
    lock = FRONTEND / "package-lock.json"
    stamp = FRONTEND / "node_modules" / ".installed-for"
    wanted = sha256_of(lock)
    if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == wanted:
        return
    npm = shutil.which("npm", path=env["PATH"])
    if not npm:
        raise Stop("找不到 npm。")
    try:
        run(
            [npm, "ci", "--no-audit", "--no-fund"],
            cwd=FRONTEND,
            env=env,
            log="install-frontend.log",
            what="安装前端依赖",
        )
    except Stop:
        say("    从官方源安装没成功，换国内镜像再试一次……")
        run(
            [npm, "ci", "--no-audit", "--no-fund", f"--registry={NPM_MIRROR}"],
            cwd=FRONTEND,
            env=env,
            log="install-frontend.log",
            what="安装前端依赖",
        )
    stamp.write_text(wanted, encoding="utf-8")


def migrate(env: dict[str, str]) -> None:
    run(
        ["uv", "run", "--no-sync", "alembic", "upgrade", "head"],
        cwd=BACKEND,
        env=env,
        log="migrate.log",
        what="建表",
    )


# ---------- 5. 启动服务 ----------


class Services:
    def __init__(self, env: dict[str, str]) -> None:
        self.env = env
        self.procs: list[tuple[str, subprocess.Popen[bytes], Path]] = []

    def start(self, name: str, cmd: list[str], cwd: Path, log: str) -> None:
        log_path = LOGS / log
        out = log_path.open("ab")
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=self.env,
            stdout=out,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
        out.close()
        self.procs.append((name, proc, log_path))

    def dead(self) -> tuple[str, Path] | None:
        """有哪个服务自己退出了。"""
        for name, proc, log_path in self.procs:
            if proc.poll() is not None:
                return name, log_path
        return None

    def wait_ready(self, port: int, name: str, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if port_open(port):
                return
            if gone := self.dead():
                raise Stop(f"{gone[0]}启动失败。详细信息在 {gone[1]}")
            time.sleep(0.5)
        raise Stop(f"{name}在 {int(seconds)} 秒内没有启动起来。详细信息在 {LOGS}")

    def stop(self) -> None:
        for _, proc, _ in self.procs:
            if proc.poll() is None:
                if IS_WINDOWS:
                    # 连同它启动的子进程一起结束
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                else:
                    proc.terminate()
        for _, proc, _ in self.procs:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


def check_before_start() -> None:
    if IS_WINDOWS and not str(ROOT).isascii():
        raise Stop(
            f"当前文件夹的路径里有中文或特殊字符：{ROOT}\n"
            "数据库在这样的路径下可能启动不了。请把整个文件夹移到纯英文路径下"
            "（例如 C:\\VisaInterview），再运行。"
        )
    for port, name in ((BACKEND_PORT, "后端"), (FRONTEND_PORT, "前端")):
        if port_open(port):
            raise Stop(
                f"{port} 端口已经被占用（{name}要用）。"
                "可能是系统已经在运行——看看有没有另一个启动窗口开着；"
                f"如果是别的软件占用，请先关掉它。已经在运行的话直接打开 {APP_URL} 即可。"
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="一键启动 VisaInterview")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    args = parser.parse_args()

    LOGS.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"

    say("VisaInterview 面签准备系统")
    say("=" * 40)

    database = Database(env)
    services = Services(env)
    total = 5
    try:
        check_before_start()

        step(1, total, "检查模型服务配置")
        ensure_model_config(env)

        step(2, total, "准备运行环境（第一次要下载，可能需要十几分钟）")
        ensure_node(env)
        install_backend(env)
        install_frontend(env)

        step(3, total, "启动数据库")
        database.ensure_running()
        migrate(env)

        step(4, total, "启动系统")
        services.start(
            "后端",
            [
                "uv",
                "run",
                "--no-sync",
                "uvicorn",
                "app.main:create_app",
                "--factory",
                "--port",
                str(BACKEND_PORT),
            ],
            BACKEND,
            "backend.log",
        )
        services.start(
            "后台任务进程",
            ["uv", "run", "--no-sync", "python", "-m", "app.worker"],
            BACKEND,
            "worker.log",
        )
        node = shutil.which("node", path=env["PATH"]) or "node"
        services.start(
            "前端",
            # --bypass-lock：Vite 会在 node_modules/.vite/lock 里记下自己的进程号，电脑直接重启时
            # 来不及删；重启后这个号可能被别的程序用上，Vite 就误以为前端已经在运行而拒绝启动。
            # 前面已经确认过 5173 端口没人占，所以这里跳过它的检查是安全的。
            [
                node,
                str(FRONTEND / "node_modules" / "vite" / "bin" / "vite.js"),
                "--bypass-lock",
            ],
            FRONTEND,
            "frontend.log",
        )
        services.wait_ready(BACKEND_PORT, "后端", 90)
        services.wait_ready(FRONTEND_PORT, "前端", 90)

        step(5, total, "启动完成")
        say(f"    请用 Chrome 或 Edge 打开：{APP_URL}")
        say("    使用期间不要关闭这个窗口。用完后按 Ctrl+C，或直接关掉这个窗口。")
        if not args.no_browser:
            webbrowser.open(APP_URL)

        while True:
            time.sleep(1)
            if gone := services.dead():
                raise Stop(f"{gone[0]}意外退出了。详细信息在 {gone[1]}")
    except KeyboardInterrupt:
        say("\n正在停止……")
        return 0
    except Stop as stop:
        say(f"\n出错了：{stop}")
        return 1
    finally:
        services.stop()
        database.stop()
        say("已停止。")


if __name__ == "__main__":
    sys.exit(main())
