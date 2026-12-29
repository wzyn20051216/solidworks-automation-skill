"""
SolidWorks 连接工具
提供连接到 SolidWorks 实例的各种方法
"""
import os
import tempfile
import time
from pathlib import Path
try:
    from .sw_file_load import SolidWorksDocumentOpenError, classify_sw_file_load_errors, classify_sw_file_load_warnings
except ImportError:
    from sw_file_load import SolidWorksDocumentOpenError, classify_sw_file_load_errors, classify_sw_file_load_warnings

try:
    from .sw_preflight import ensure_solidworks_installed, import_com_dependencies
except ImportError:
    from sw_preflight import ensure_solidworks_installed, import_com_dependencies

pythoncom, win32com_client, VARIANT = import_com_dependencies()
try:
    from .sw_process import solidworks_processes
except ImportError:
    from sw_process import solidworks_processes


DOC_TYPE_MAP = {
    "part": 1,
    "prt": 1,
    "sldprt": 1,
    "assembly": 2,
    "asm": 2,
    "sldasm": 2,
    "drawing": 3,
    "drw": 3,
    "slddrw": 3,
}

DOC_TYPE_LABELS = {
    "part": "零件",
    "assembly": "装配体",
    "drawing": "工程图",
}

DEFAULT_TEMPLATE_PREFS = {
    "part": 8,       # swUserPreferenceStringValue_e.swDefaultTemplatePart
    "assembly": 9,   # swUserPreferenceStringValue_e.swDefaultTemplateAssembly
    "drawing": 10,   # swUserPreferenceStringValue_e.swDefaultTemplateDrawing
}

SW_ALWAYS_USE_DEFAULT_TEMPLATES = 111


class SolidWorksConnectionError(RuntimeError):
    """带阶段和错误码的 SolidWorks 连接错误。"""

    def __init__(self, code, stage, message):
        self.code = code
        self.stage = stage
        super().__init__(f"[{code}] {stage}: {message}")


class _LaunchGuard:
    """跨进程启动互斥；Windows 使用命名 Mutex，其它平台使用独占锁文件。"""

    def __init__(self, name="CADStudio.SolidWorks.Launch"):
        self.name = name
        self.handle = None
        self.path = Path(tempfile.gettempdir()) / "cad-studio-solidworks-launch.lock"
        self._owns_file = False

    def __enter__(self):
        if os.name == "nt":
            import ctypes

            kernel32 = ctypes.windll.kernel32
            from ctypes import wintypes
            kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            self.handle = kernel32.CreateMutexW(None, False, self.name)
            if not self.handle:
                raise SolidWorksConnectionError("SW_MUTEX", "locking", "无法创建 SolidWorks 启动互斥锁")
            wait_result = kernel32.WaitForSingleObject(self.handle, 15000)
            if wait_result not in (0, 0x80):
                kernel32.CloseHandle(self.handle)
                self.handle = None
                raise SolidWorksConnectionError("SW_MUTEX_TIMEOUT", "locking", "等待其它启动任务超时")
            return self

        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)
            self._owns_file = True
        except FileExistsError as exc:
            try:
                stale_pid = int(self.path.read_text(encoding="ascii").strip())
                os.kill(stale_pid, 0)
            except (ProcessLookupError, ValueError):
                self.path.unlink(missing_ok=True)
                return self.__enter__()
            raise SolidWorksConnectionError("SW_MUTEX_BUSY", "locking", "已有 SolidWorks 启动任务") from exc
        return self

    def __exit__(self, *_):
        if os.name == "nt" and self.handle:
            import ctypes

            ctypes.windll.kernel32.ReleaseMutex(self.handle)
            ctypes.windll.kernel32.CloseHandle(self.handle)
            self.handle = None
        elif self._owns_file:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            self._owns_file = False


_MEMBER_UNSET = object()


def get_com_member(obj, attr_name, *args, default=_MEMBER_UNSET):
    """
    兼容 pywin32 中“同一成员在不同环境下可能是属性也可能是方法”的情况。

    参数:
        obj: COM 对象
        attr_name: 成员名称
        *args: 当成员可调用时传入的参数
        default: 当成员不存在时返回的值；未提供则按旧行为抛出 AttributeError

    返回:
        成员值或调用结果；成员缺失且提供了 default 时返回 default
    """
    try:
        member = getattr(obj, attr_name)
    except AttributeError:
        if default is not _MEMBER_UNSET:
            return default
        raise
    if args:
        return member(*args)
    try:
        return member() if callable(member) else member
    except Exception as exc:
        message = str(exc)
        if "-2147352573" in message or "找不到成员" in message or "Member not found" in message:
            return member
        raise


def safe_get_com_member(obj, attr_name, *args):
    """
    读取 COM 成员，兼容 pywin32 中伪可调用属性。

    保留该别名便于其它模块表达“安全读取”的意图；核心逻辑统一在 get_com_member。
    """
    return get_com_member(obj, attr_name, *args)


def create_empty_dispatch_variant():
    """创建可传给 COM 接口的空 Dispatch 参数。"""
    return VARIANT(pythoncom.VT_DISPATCH, None)


def normalize_doc_type(doc_type):
    """
    规范化文档类型名称。

    参数:
        doc_type: "part"、"assembly"、"drawing" 或常见缩写/扩展名

    返回:
        (name, enum_value) 元组
    """
    key = str(doc_type).strip().lower().lstrip(".")
    enum_value = DOC_TYPE_MAP.get(key)
    if enum_value is None:
        raise ValueError(f"未知文档类型: {doc_type}")

    name_map = {1: "part", 2: "assembly", 3: "drawing"}
    return name_map[enum_value], enum_value


def _expand_path(file_path):
    """展开用户目录和环境变量，并返回绝对路径。"""
    return os.path.abspath(os.path.expandvars(os.path.expanduser(file_path)))


def _ensure_parent_dir(file_path):
    """确保输出文件的父目录存在。"""
    parent = os.path.dirname(_expand_path(file_path))
    if parent:
        os.makedirs(parent, exist_ok=True)


def _prog_id_for_version(version):
    """返回 SolidWorks 年份对应的 ProgID。"""
    if version is None:
        return "SldWorks.Application"
    try:
        year = int(version)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"SolidWorks 版本必须是年份，例如 2024: {version}") from exc
    if year < 2010 or year > 2035:
        raise ValueError(f"不支持的 SolidWorks 版本年份: {year}")
    return f"SldWorks.Application.{(year - 2000) + 8}"


def _read_active_document(sw):
    """读取活动文档，兼容 COM 属性/方法差异。"""
    try:
        return get_com_member(sw, "ActiveDoc", default=None)
    except Exception:
        return None


def _wait_until_ready(sw, timeout_seconds):
    """等待 COM 服务器可读，避免固定 sleep 导致 UI 假死。"""
    deadline = time.monotonic() + max(0.1, float(timeout_seconds))
    last_error = None
    while time.monotonic() < deadline:
        try:
            get_com_member(sw, "RevisionNumber")
            return
        except Exception as exc:
            last_error = exc
            time.sleep(0.1)
    raise SolidWorksConnectionError(
        "SW_START_TIMEOUT", "ready", f"SolidWorks 启动超时（{timeout_seconds:.1f}s）: {last_error or 'COM 未就绪'}"
    )


def close_owned_solidworks(sw, started_by_cad_studio, expected_pid=None):
    """只退出由当前 CAD Studio 会话启动的 SolidWorks 实例。"""
    if not started_by_cad_studio:
        return False
    if expected_pid is not None:
        try:
            if int(get_com_member(sw, "GetProcessID")) != int(expected_pid):
                return False
        except Exception:
            return False
    for member_name in ("ExitApp", "Quit"):
        try:
            member = getattr(sw, member_name)
            member() if callable(member) else None
            return True
        except Exception:
            continue
    return False


def _attach_existing_with_pid_check(before, requested_version):
    """仅用于明确启用的构造器附着回退，不取得未知进程的退出所有权。"""
    if not before or any(year is None for year in before.values()):
        raise SolidWorksConnectionError("SW_FALLBACK_IDENTITY_UNKNOWN", "attach", "既有实例版本不明，拒绝附着回退")
    candidates = {pid: year for pid, year in before.items()
                  if requested_version is None or year == int(requested_version)}
    if len(candidates) != 1:
        raise SolidWorksConnectionError("SW_FALLBACK_AMBIGUOUS", "attach", "目标版本实例不唯一，拒绝附着回退")
    expected_pid, expected_year = next(iter(candidates.items()))
    candidate = win32com_client.Dispatch(_prog_id_for_version(expected_year))
    actual_pid = int(get_com_member(candidate, "GetProcessID"))
    if actual_pid != expected_pid:
        raise SolidWorksConnectionError("SW_FALLBACK_PID_MISMATCH", "attach", "构造器未返回目标既有实例；停止操作且不退出身份不符的进程，请检查实例清单")
    if get_sw_version(candidate)["year"] != expected_year:
        raise SolidWorksConnectionError("SW_FALLBACK_VERSION_MISMATCH", "attach", "附着实例版本不符，停止操作")
    after = solidworks_processes()
    if after != before:
        raise SolidWorksConnectionError("SW_FALLBACK_PROCESS_CHANGED", "attach", "附着前后CAD实例清单变化，停止操作")
    return candidate


def connect_solidworks(version=None, wait_seconds=5, visible=True, return_metadata=False):
    """
    连接到 SolidWorks 实例。

    参数:
        version: SolidWorks 版本年份（如 2024），None 则自动检测
        wait_seconds: 启动新实例后等待秒数
        visible: 启动新实例后是否显示窗口

    返回:
        (sw, model) 元组，model 可能为 None（无打开的文档时）

    SW_ATTACH_EXISTING_DISPATCH=1 允许 ROT 不可用时尝试经 PID/版本核对的附着；
    默认禁用，因为构造器在部分环境可能启动新实例。
    """
    ensure_solidworks_installed()
    prog_id = _prog_id_for_version(version)
    sw = None
    launched_here = False
    dispatched = False

    # 启动和附着共享同一把互斥锁，避免多个 worker 同时拉起实例。
    with _LaunchGuard():
        before = solidworks_processes()
        try:
            sw = win32com_client.GetActiveObject(prog_id)
            print(f"已连接到运行中的 SolidWorks 实例（ProgID: {prog_id}）")
        except Exception as attach_error:
            try:
                if before is None:
                    raise SolidWorksConnectionError("SW_PROCESS_STATE_UNAVAILABLE", "attach", "无法读取 CAD 进程状态，已阻止不确定的启动")
                if before and (version is None or any(year is None or year == int(version) for year in before.values())):
                    # ROT 尚未注册时等待已有实例，禁止重复 Dispatch 启动同版本。
                    deadline = time.monotonic() + max(.1, float(wait_seconds))
                    while time.monotonic() < deadline:
                        try:
                            sw = win32com_client.GetActiveObject(prog_id)
                            break
                        except Exception:
                            time.sleep(.1)
                    if sw is None:
                        if os.environ.get("SW_ATTACH_EXISTING_DISPATCH") == "1":
                            sw = _attach_existing_with_pid_check(before, version)
                        else:
                            raise SolidWorksConnectionError("SW_INSTANCE_NOT_READY", "attach", "已有实例尚不可连接，已阻止重复启动。请检查启动弹窗，并确认脚本与 SOLIDWORKS 在同一桌面账户及权限级别下运行")
                if sw is None:
                    sw = win32com_client.Dispatch(prog_id)
                    dispatched = True
                    try:
                        pid = int(get_com_member(sw, "GetProcessID"))
                        launched_here = before is not None and pid > 0 and pid not in before
                    except Exception:
                        launched_here = False
                # visible 只适用于本轮新启动的实例，附着不得改变用户窗口。
                if launched_here:
                    try:
                        sw.Visible = visible
                    except Exception:
                        pass
                print(f"已连接 SolidWorks（ProgID: {prog_id}）")
                _wait_until_ready(sw, wait_seconds)
            except SolidWorksConnectionError:
                close_owned_solidworks(sw, launched_here)
                raise
            except Exception as launch_error:
                close_owned_solidworks(sw, launched_here)
                raise SolidWorksConnectionError(
                    "SW_LAUNCH_FAILED", "launch", f"无法启动 {prog_id}: {launch_error}; attach={attach_error}"
                ) from launch_error

        _wait_until_ready(sw, wait_seconds)
        if dispatched and before is not None:
            pid = int(get_com_member(sw, "GetProcessID"))
            launched_here = pid > 0 and pid not in before
        actual = get_sw_version(sw)
        if version is not None and actual["year"] != int(version):
            close_owned_solidworks(sw, launched_here)
            raise SolidWorksConnectionError("SW_VERSION_MISMATCH", "verify", f"请求 {version}，实际连接 {actual['year']}")

    if sw is None:
        raise SolidWorksConnectionError("SW_NO_INSTANCE", "connect", "未获得 SolidWorks COM 实例")

    model = _read_active_document(sw)
    if model:
        doc_types = {1: "零件", 2: "装配体", 3: "工程图"}
        doc_type = get_com_member(model, "GetType")
        title = get_com_member(model, "GetTitle")
        print(f"当前文档: {title} (类型: {doc_types.get(doc_type, '未知')})")
    else:
        print("当前没有打开的文档")

    metadata = {
        "prog_id": prog_id,
        "requested_version": int(version) if version is not None else None,
        "started_by_cad_studio": launched_here,
        "actual_version": actual["year"],
        "actual_revision": actual["revision"],
        "process_id": get_com_member(sw, "GetProcessID", default=None),
    }
    return (sw, model, metadata) if return_metadata else (sw, model)


def get_sw_version(sw):
    """获取 SolidWorks 版本信息。"""
    rev = get_com_member(sw, "RevisionNumber")
    major = int(rev.split(".")[0])
    year = major - 8 + 2000
    return {"revision": rev, "year": year, "major": major}


def find_template(sw, doc_type="part"):
    """
    自动查找 SolidWorks 文档模板。

    参数:
        sw: SolidWorks 应用对象
        doc_type: "part" | "assembly" | "drawing"

    返回:
        模板文件路径字符串
    """
    doc_type, _ = normalize_doc_type(doc_type)

    suffix = {"part": ".prtdot", "assembly": ".asmdot", "drawing": ".drwdot"}[doc_type]
    labels = (DOC_TYPE_LABELS[doc_type], doc_type)

    def rank(path):
        stem = path.stem.casefold()
        return (stem not in labels, not any(label in stem for label in labels),
                "gb" not in stem, stem, path.name)

    def choose(root):
        try:
            if root.is_file():
                return root if root.suffix.lower() == suffix else None
            files = (f for f in root.iterdir() if f.suffix.lower() == suffix)
            for f in sorted(files, key=rank):
                try:
                    if not f.name.startswith("~$") and f.is_file():
                        return f
                except OSError:
                    continue
            return None
        except OSError:
            return None

    try:
        preference = sw.GetUserPreferenceStringValue(DEFAULT_TEMPLATE_PREFS[doc_type])
    except Exception:
        preference = None
    for value in str(preference or "").split(";"):
        value = value.strip().strip('"')
        if value:
            match = choose(Path(_expand_path(value)))
            if match:
                return str(match)

    # 优先使用当前会话的版本和安装路径，避免跨版本误选。只查模板目录，不递归扫盘。
    data = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "SOLIDWORKS"
    roots = []
    try:
        year = get_sw_version(sw)["year"]
        roots.append(data / f"SOLIDWORKS {year}" / "templates")
    except Exception:
        year = None
    try:
        location = get_com_member(sw, "GetExecutablePath")
    except Exception:
        location = None
    if location:
        install = Path(str(location))
        if install.name.casefold() == "sldworks.exe":
            install = install.parent
        if install.is_absolute() and install != install.parent:
            roots.extend([install / "templates", install / "lang" / "chinese-simplified",
                          install / "lang" / "english", install])
            if install.name.casefold() == "solidworks" and install.parent.parent != install.parent:
                roots.append(install.parent / "templates")
    if year is None:
        try:
            roots.extend(sorted(data.glob("SOLIDWORKS */templates"), reverse=True))
        except OSError:
            pass
    standard = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "SOLIDWORKS Corp" / "SOLIDWORKS"
    roots.extend([standard / "lang" / "chinese-simplified", standard / "lang" / "english"])
    for root in roots:
        match = choose(root)
        if match:
            return str(match)

    raise FileNotFoundError(f"无法找到 {doc_type} 模板文件，请手动指定路径")


def ensure_default_templates(sw):
    """
    @brief 配置默认模板并关闭新建文件模板选择提示。
    @param sw SolidWorks 应用对象。
    @return 字典，包含已确认的默认模板路径。
    """
    templates = {}
    for doc_type, preference in DEFAULT_TEMPLATE_PREFS.items():
        template_path = find_template(sw, doc_type)
        templates[doc_type] = template_path
        current_path = str(sw.GetUserPreferenceStringValue(preference) or "")
        if _expand_path(current_path) != _expand_path(template_path):
            sw.SetUserPreferenceStringValue(preference, template_path)
    try:
        sw.SetUserPreferenceToggle(SW_ALWAYS_USE_DEFAULT_TEMPLATES, True)
    except Exception as exc:
        print(f"提示: 无法设置始终使用默认模板: {exc}")
    return templates


def snapshot_open_documents(sw, *, strict=False):
    """
    快照当前已打开的文档标题集合。

    ISldWorks.GetDocuments 返回当前会话全部打开文档；部分版本在无文档时返回
    None 而非空数组。标题是判定"新建结果"的稳定标识，因为 NewDocument 成功后
    新文档尚未保存，GetPathName 为空字符串，无法用路径区分。
    """
    titles = set()
    try:
        documents = get_com_member(sw, "GetDocuments")
    except Exception as error:
        if strict:
            raise SolidWorksConnectionError("SW_DOCUMENT_STATE_UNAVAILABLE", "documents", "无法读取打开文档清单，已阻止新建") from error
        return titles
    for document in documents or ():
        try:
            titles.add(str(get_com_member(document, "GetTitle")))
        except Exception as error:
            if strict:
                raise SolidWorksConnectionError("SW_DOCUMENT_STATE_UNAVAILABLE", "documents", "无法确认已有文档身份，已阻止新建") from error
            continue
    return titles


def document_budget():
    """@brief 读取会话文档预算；默认 8 个顶层文档。"""
    try:
        return max(1, int(os.environ.get("SW_MAX_DOCUMENTS", "8")))
    except (TypeError, ValueError):
        return 8


def _normalized_path(value):
    try:
        text = str(value or "").strip()
    except Exception:
        return ""
    return os.path.normcase(os.path.abspath(text)) if text else ""


def _collect_component_paths(assembly, collected):
    """@brief 递归收集装配体引用的全部组件路径，用于区分顶层文档。"""
    try:
        components = get_com_member(assembly, "GetComponents", False) or ()
    except Exception:
        return
    for component in components:
        try:
            collected.add(_normalized_path(get_com_member(component, "GetPathName")))
            child = get_com_member(component, "GetModelDoc2")
            if child is not None and int(get_com_member(child, "GetType")) == 2:
                _collect_component_paths(child, collected)
        except Exception:
            continue


def top_level_documents(sw):
    """
    @brief 返回用户真正打开的顶层文档，排除装配体组件。

    组件随装配体加载，把它们计入预算会阻止正常的多零件工程；预算只应约束
    用户显式打开的顶层项目文档。
    """
    documents = list(get_com_member(sw, "GetDocuments") or ())
    component_paths = set()
    for document in documents:
        try:
            if int(get_com_member(document, "GetType")) == 2:
                _collect_component_paths(document, component_paths)
        except Exception:
            continue
    top_level = []
    for document in documents:
        path = _normalized_path(get_com_member(document, "GetPathName"))
        if path and path in component_paths:
            continue
        top_level.append(document)
    return top_level


def count_top_level_documents(sw):
    """@brief 顶层文档数量；读取失败时回退为全部文档数量。"""
    try:
        return len(top_level_documents(sw))
    except Exception:
        try:
            return len(get_com_member(sw, "GetDocuments") or ())
        except Exception:
            return 0


def _find_new_document(sw, preexisting_titles):
    """
    在新建文档后定位真正的新文档。

    只返回标题不在 preexisting_titles 中的文档。绝不回退到裸 ActiveDoc：
    当 NewDocument 失败或返回 None 时，ActiveDoc 可能是用户先前打开的另一个
    文档，把它当作新建结果会让后续所有特征静默画到错误的文档上。
    """
    try:
        documents = get_com_member(sw, "GetDocuments")
    except Exception:
        return None
    for document in documents or ():
        try:
            title = str(get_com_member(document, "GetTitle"))
        except Exception:
            continue
        if title and title not in preexisting_titles:
            return document
    return None


def new_document(sw, doc_type="part", template_path=None, *, max_documents=None):
    """
    创建新文档。

    参数:
        sw: SolidWorks 应用对象
        doc_type: "part" | "assembly" | "drawing"
        template_path: 模板路径，None 则自动查找

    返回:
        新建的 IModelDoc2 对象

    异常:
        RuntimeError: 无法创建文档。此前的实现会在 NewDocument 返回 None 时
            盲取 sw.ActiveDoc，可能把用户已打开的文档误判为新建结果；现在改为
            按文档标题差集定位，定位不到就显式报错。
    """
    doc_type, _ = normalize_doc_type(doc_type)
    if not template_path:
        template_path = find_template(sw, doc_type)
    else:
        template_path = _expand_path(template_path)

    preexisting_titles = snapshot_open_documents(sw, strict=True)
    budget = int(max_documents if max_documents is not None else document_budget())
    if budget < 1 or count_top_level_documents(sw) >= budget:
        raise SolidWorksConnectionError("SW_DOCUMENT_BUDGET", "new_document", f"顶层文档数已达预算 {budget}；请保存并关闭本轮文档（装配体组件不计入预算）")

    model = sw.NewDocument(template_path, 0, 0, 0)
    if model is not None:
        # 正常路径：NewDocument 直接返回文档。仍需确认它确实是新文档，
        # 避免个别版本返回陈旧引用。
        try:
            if str(get_com_member(model, "GetTitle")) in preexisting_titles:
                model = None
        except Exception:
            pass

    if model is None:
        # 退化路径：NewDocument 返回 None 时，按标题差集轮询新文档。
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            model = _find_new_document(sw, preexisting_titles)
            if model is not None:
                break
            time.sleep(0.25)

    if model is None:
        raise RuntimeError(
            f"创建{DOC_TYPE_LABELS.get(doc_type, doc_type)}文档失败：SolidWorks 未返回新文档。"
            f"请确认模板可用（{template_path}）且未弹出模态对话框阻塞自动化。"
        )

    print(f"已创建新{DOC_TYPE_LABELS.get(doc_type, doc_type)}文档")
    return model


def open_document(sw, file_path, read_only=False, silent=False, raise_on_error=False):
    """
    打开已有文档。

    参数:
        sw: SolidWorks 应用对象
        file_path: 文件完整路径
        read_only: 是否以只读模式打开
        silent: 是否静默打开
        raise_on_error: 打开失败时是否抛出异常

    返回:
        IModelDoc2 对象
    """
    file_path = _expand_path(file_path)
    if not os.path.exists(file_path):
        message = f"文件不存在: {file_path}"
        if raise_on_error:
            raise FileNotFoundError(message)
        print(message)
        return None

    # 装配体会把组件文档加载到当前会话；再次 OpenDoc6 可能返回
    # swFileWithSameTitleAlreadyOpen。复用同一路径对象也能保留文档所有权。
    try:
        existing_model = sw.GetOpenDocumentByName(file_path)
    except Exception:
        existing_model = None
    if existing_model is not None:
        print(f"已复用打开文档: {file_path}")
        return existing_model

    ext = os.path.splitext(file_path)[1].lower()
    if ext in {".sldprt", ".sldasm", ".slddrw"}:
        budget = document_budget()
        if count_top_level_documents(sw) >= budget:
            raise SolidWorksConnectionError(
                "SW_DOCUMENT_BUDGET",
                "open_document",
                f"顶层文档数已达预算 {budget}；请先关闭不再使用的项目（装配体组件不计入预算）",
            )
    foreign_exts = {".step", ".stp", ".igs", ".iges"}
    type_map = {".sldprt": 1, ".sldasm": 2, ".slddrw": 3}

    errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    warnings = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    options = 2 if read_only else 0  # swOpenDocOptions_ReadOnly = 2
    if silent:
        options |= 1  # swOpenDocOptions_Silent = 1

    if ext in foreign_exts:
        if read_only:
            print("提示: LoadFile4 导入外来 CAD 文件时不支持 read_only，已忽略该参数")
        if silent:
            print("提示: LoadFile4 导入外来 CAD 文件时不支持 OpenDoc6 silent 选项，已忽略该参数")
        ensure_default_templates(sw)
        import_data = sw.GetImportFileData(file_path)
        if import_data is None:
            message = f"获取导入数据失败: {file_path}"
            if raise_on_error:
                raise RuntimeError(message)
            print(message)
            return None
        # 非 DXF/DWG、非 Pro/E 外来文件应传 "r"，表示导入为新的 SolidWorks 文档；
        # 空字符串会在部分 SW2024 环境中弹出模板选择对话框并阻塞自动化。
        try:
            model = sw.LoadFile4(file_path, "r", import_data, errors)
        except TypeError:
            # SW2026 的 makepy 强类型代理会对 LoadFile4 的 [out] long
            # 再执行 int(VARIANT)，与 OpenDoc6 的已知问题相同。动态代理
            # 可以正确保留 by-ref 错误码，同时继续复用已取得的导入选项。
            ole_object = getattr(sw, "_oleobj_", None)
            if ole_object is None:
                raise
            dynamic_sw = win32com_client.dynamic.DumbDispatch(ole_object, "SldWorks.Application")
            model = dynamic_sw.LoadFile4(file_path, "r", import_data, errors)
        warnings.value = 0
    else:
        doc_type = type_map.get(ext, 1)
        try:
            model = sw.OpenDoc6(file_path, doc_type, options, "", errors, warnings)
        except TypeError:
            # SW2024 的 makepy 强类型代理可能对 [out] long 再做 int(VARIANT)，
            # 动态代理会把显式 by-ref VARIANT 正确传给原生 OpenDoc6。
            ole_object = getattr(sw, "_oleobj_", None)
            if ole_object is None:
                raise
            dynamic_sw = win32com_client.dynamic.DumbDispatch(ole_object, "SldWorks.Application")
            model = dynamic_sw.OpenDoc6(file_path, doc_type, options, "", errors, warnings)
        if isinstance(model, (tuple, list)):
            values = list(model)
            model = values[0] if values else None
            if len(values) > 1 and values[1] is not None:
                errors.value = int(values[1])
            if len(values) > 2 and values[2] is not None:
                warnings.value = int(values[2])
    if model:
        print(f"已打开: {file_path}")
    else:
        message = f"打开失败, 错误码: {errors.value} ({classify_sw_file_load_errors(errors.value)}), 警告码: {warnings.value} ({classify_sw_file_load_warnings(warnings.value)})"
        if raise_on_error:
            raise SolidWorksDocumentOpenError(message, errors.value, warnings.value)
        print(message)
    return model


def save_document(model, file_path=None):
    """
    保存文档。

    参数:
        model: IModelDoc2 对象
        file_path: 另存为路径，None 则保存到当前位置

    返回:
        bool 成功/失败
    """
    errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    warnings = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)

    if file_path:
        file_path = _expand_path(file_path)
        _ensure_parent_dir(file_path)
        success = model.Extension.SaveAs(
            file_path, 0, 1, create_empty_dispatch_variant(), errors, warnings
        )
    else:
        success = model.Save3(1, errors, warnings)

    if success:
        print(f"保存成功: {file_path or get_com_member(model, 'GetPathName')}")
    else:
        print(f"保存失败, 错误码: {errors.value}, 警告码: {warnings.value}")
    return bool(success)


def save_part_safe(doc, path):
    """保存新零件到全新路径。已有目标一律保留，避免锁定或旧文件造成假成功。"""
    target = Path(_expand_path(path)).resolve()
    if target.suffix.lower() != ".sldprt" or get_com_member(doc, "GetType") != 1:
        raise ValueError("仅支持将零件保存为 .SLDPRT")
    if target.exists():
        raise FileExistsError(f"目标已存在，请改用新文件名: {target}")
    # 沿用带显式 Dispatch 空值和 BYREF 错误码的 SaveAs，避免传入无类型 None。
    if not save_document(doc, str(target)):
        raise RuntimeError(f"保存失败，请检查同名文档或文件锁: {target}")
    actual = get_com_member(doc, "GetPathName")
    if not actual or Path(actual).resolve() != target or not target.is_file() or not target.stat().st_size:
        raise RuntimeError(f"保存后路径或文件大小校验失败: {target}")
    return str(target)


def mm(value):
    """毫米转米（SolidWorks API 单位）。"""
    return value / 1000.0


def deg(value):
    """角度转弧度。"""
    import math
    return value * math.pi / 180.0
