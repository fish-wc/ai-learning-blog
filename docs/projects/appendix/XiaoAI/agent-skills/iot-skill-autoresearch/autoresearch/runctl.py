"""runctl.py：状态机与运行记录的唯一写入通道（精简方案 v0.12 §5/§6）。

- run_state.json 只允许经本模块写入；
- 状态集合是 MVP 最小闭环：created → baseline_frozen → evidence_ready →
  proposal_ready → candidate_ready → gated → holdout_confirmed → staged →
  promoted，加上 rejected / blocked / cancelled（25 状态的完整远程编排
  明确不纳入 MVP）；
- 表里没有的 (state, event) 一律 TransitionError → exit 3；
- 每次迁移追加事件日志并持 run 目录锁，断点恢复只认事件序号连续的日志。
"""

from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .lib.artifacts import write_json_atomic
from .lib.events import append_event, load_events
from .lib.hashing import sha256_canonical_json
from .lib.lock import FileLock
from .lib.schema import SchemaError, load_json, validate

CREATED_BY = f"runctl.py@{__version__}"

# ------------------------------------------------------- 状态集合（v0.12 最小闭环）

STATES = (
    "created", "baseline_frozen", "evidence_ready", "proposal_ready",
    "candidate_ready", "gated", "holdout_confirmed", "staged", "rejected",
    "promoted", "blocked", "cancelled",
)

TERMINAL_STATES = ("promoted", "rejected", "cancelled")
RECOVERABLE_STATES = ("blocked",)

# ------------------------------------------------------- 状态转移表（最小闭环）
# (当前状态, 事件) -> 下一状态。guard 由命令代码在迁移前校验；
# 表里没有的组合一律非法（exit 3）。

TRANSITIONS = {
    ("created", "snapshot"): "baseline_frozen",
    ("baseline_frozen", "analyze"): "evidence_ready",
    ("evidence_ready", "propose"): "proposal_ready",
    ("proposal_ready", "compile"): "candidate_ready",
    ("candidate_ready", "gate"): "gated",
    ("candidate_ready", "gate_reject"): "rejected",
    # holdout 只在 selection 资格满足（gated + accept）后使用；
    # 非退化确认进 holdout_confirmed，明确退化按 gate_reject 入拒绝记录
    ("gated", "holdout"): "holdout_confirmed",
    ("gated", "gate_reject"): "rejected",
    ("holdout_confirmed", "stage"): "staged",
    ("staged", "promote"): "promoted",
}

# 通配事件：任何非终态、非恢复态都可显式进入 blocked / cancelled
_WILDCARD_EVENTS = {"block": "blocked", "cancel": "cancelled"}
# resume：从 blocked 回到进入时的来源状态（补齐事实后重新判定）

RUN_STATE_FILE = "run_state.json"
EVENT_LOG_FILE = "events.jsonl"
CONFIG_SNAPSHOT_FILE = "config.snapshot.json"
RUN_LOCK_FILE = ".run.lock"


class TransitionError(Exception):
    """前置状态不满足或非法状态迁移（exit 3）。"""


class ContractError(Exception):
    """契约 / 数据失败（exit 2）。"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def schemas_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "schemas"


def load_schema(name: str) -> dict:
    return load_json(schemas_dir() / name)


# ------------------------------------------------------------------ 配置加载

def load_config(config_path: str | Path) -> dict:
    """加载运行配置。JSON 直接用标准库；YAML 需要环境提供 PyYAML。"""
    p = Path(config_path)
    if not p.is_file():
        raise ContractError(f"配置文件不存在: {p}")
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() == ".json":
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise ContractError(f"配置 JSON 解析失败: {p}: {e}") from e
    try:
        import yaml  # type: ignore
    except ImportError as e:
        raise ContractError(
            f"读取 YAML 配置需要 PyYAML；当前环境未安装。可改用 JSON 配置: {p}"
        ) from e
    try:
        return yaml.safe_load(text)
    except Exception as e:  # PyYAML 异常族不在本模块契约内，统一兜底
        raise ContractError(f"配置 YAML 解析失败: {p}: {e}") from e


def _require_keys(obj: dict, keys, where: str) -> None:
    if not isinstance(obj, dict):
        raise ContractError(f"配置 {where} 必须是对象")
    missing = [k for k in keys if k not in obj]
    if missing:
        raise ContractError(f"配置 {where} 缺少字段 {missing}")


def _require_nonblank_str(value, path: str) -> None:
    """配置字符串字段：必须存在、是字符串、去除空白后非空。"""
    if not isinstance(value, str) or not value.strip():
        raise ContractError(
            f"配置 {path} 必须是非空白字符串，实际 {value!r}"
        )


def _require_bool(value, path: str) -> None:
    if not isinstance(value, bool):
        raise ContractError(f"配置 {path} 必须是布尔值，实际 {value!r}")


def _require_int(value, path: str, *, minimum: int) -> None:
    # bool 是 int 子类，必须先排除
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ContractError(
            f"配置 {path} 必须是 >= {minimum} 的整数，实际 {value!r}")


# 主指标当前唯一支持取值（新增指标先扩展 compare/gate 并补测试）
SUPPORTED_PRIMARY_METRICS = ("availability_rate",)
_USABLE_RULE_RE = re.compile(r"^score_gte_(\d+(?:\.\d+)?)$")


def validate_config(cfg: dict) -> None:
    """run create 的配置校验（v0.12 §7 最小配置：非法配置 exit 2，无副作用）。

    只保留 MVP 可调参数：目标技能 / 评测配置、三切分、编辑预算、
    反思口径（reflect_on_success）与门禁阈值；远程预算、环境锁、
    发布策略等外围治理不纳入最小闭环。
    """
    _require_keys(cfg, ("project", "evaluation", "splits", "metrics",
                        "optimization", "analysis", "gate"), "根节点")

    # project：目标技能单路径 + 产物根目录
    project = cfg["project"]
    _require_keys(project, ("name", "target_skill", "artifact_root"), "project")
    for key in ("name", "target_skill", "artifact_root"):
        _require_nonblank_str(project[key], f"project.{key}")

    # evaluation：外部评测委托契约（rollout 由外部技能执行，本地只消费结果）
    evaluation = cfg["evaluation"]
    _require_keys(evaluation,
                  ("recipe", "evaluator", "publish_env", "eval_env",
                   "publish_delegate", "evaluation_delegate"), "evaluation")
    for key in ("recipe", "evaluator", "publish_env", "eval_env",
                "publish_delegate", "evaluation_delegate"):
        _require_nonblank_str(evaluation[key], f"evaluation.{key}")

    # splits：analysis（反思）/ selection（候选门禁）/ holdout（泛化确认）
    splits = cfg["splits"]
    _require_keys(splits, ("analysis", "selection", "holdout"), "splits")
    for key in ("analysis", "selection", "holdout"):
        _require_nonblank_str(splits[key], f"splits.{key}")

    # metrics：主指标 + usable 判定规则
    metrics = cfg["metrics"]
    _require_keys(metrics, ("primary", "usable_rule"), "metrics")
    _require_nonblank_str(metrics["primary"], "metrics.primary")
    if metrics["primary"].strip() not in SUPPORTED_PRIMARY_METRICS:
        raise ContractError(
            f"配置 metrics.primary={metrics['primary']!r} 不受支持；"
            f"当前支持 {list(SUPPORTED_PRIMARY_METRICS)}"
        )
    _require_nonblank_str(metrics["usable_rule"], "metrics.usable_rule")
    if not _USABLE_RULE_RE.match(metrics["usable_rule"].strip()):
        raise ContractError(
            f"未知的 metrics.usable_rule {metrics['usable_rule']!r}；"
            "当前支持 score_gte_<数值>（归一化 fail-closed 判定同一规则）"
        )

    # optimization：编辑预算（SkillOpt 的 textual learning rate）
    optimization = cfg["optimization"]
    _require_keys(optimization, ("max_edits_per_candidate", "max_changed_chars",
                                 "allow_full_rewrite"), "optimization")
    _require_int(optimization["max_edits_per_candidate"],
                 "optimization.max_edits_per_candidate", minimum=1)
    _require_int(optimization["max_changed_chars"],
                 "optimization.max_changed_chars", minimum=1)
    _require_bool(optimization["allow_full_rewrite"],
                  "optimization.allow_full_rewrite")

    # analysis：反思口径（成功轨迹是否参与反思）
    analysis = cfg["analysis"]
    _require_keys(analysis, ("reflect_on_success",), "analysis")
    _require_bool(analysis["reflect_on_success"], "analysis.reflect_on_success")

    # gate：门禁阈值（主指标比较、最小覆盖率、配对胜负、基础设施失败策略）
    gate = cfg["gate"]
    _require_keys(gate, ("min_scored_coverage", "min_availability_delta",
                         "min_paired_net_wins", "block_on_infra_failure"), "gate")
    coverage = gate["min_scored_coverage"]
    if (isinstance(coverage, bool) or not isinstance(coverage, (int, float))
            or not 0 <= coverage <= 1):
        raise ContractError(
            f"配置 gate.min_scored_coverage 必须是 [0,1] 数值，实际 {coverage!r}")
    delta = gate["min_availability_delta"]
    if isinstance(delta, bool) or not isinstance(delta, (int, float)):
        raise ContractError(
            f"配置 gate.min_availability_delta 必须是数值，实际 {delta!r}")
    _require_int(gate["min_paired_net_wins"], "gate.min_paired_net_wins",
                 minimum=0)
    _require_bool(gate["block_on_infra_failure"], "gate.block_on_infra_failure")


# ------------------------------------------------------------------ RunControl

class RunControl:
    """一次优化运行的状态机句柄；所有写操作持 run 目录锁并追加事件。"""

    def __init__(self, run_dir: str | Path):
        self.run_dir = Path(run_dir)
        self.state_path = self.run_dir / RUN_STATE_FILE
        self.events_path = self.run_dir / EVENT_LOG_FILE
        self.config_path = self.run_dir / CONFIG_SNAPSHOT_FILE
        if not self.state_path.is_file():
            raise ContractError(f"不是有效 run 目录（缺少 {RUN_STATE_FILE}）: {self.run_dir}")

    # ---------------- 读取侧（无锁，只读）

    def load_state(self) -> dict:
        state = load_json(self.state_path)
        validate(state, load_schema("run_state.schema.json"))
        return state

    def load_config_snapshot(self) -> dict:
        return load_json(self.config_path)

    def load_events(self) -> list[dict]:
        return load_events(self.events_path)

    def require_state(self, *allowed: str) -> dict:
        state = self.load_state()
        if state["state"] not in allowed:
            raise TransitionError(
                f"前置状态不满足: 当前 {state['state']!r}，要求 {list(allowed)!r}"
            )
        return state

    # ---------------- 写入侧（持锁）

    def transition(self, event: str, actor: str, detail: dict | None = None,
                   from_state: str | None = None) -> dict:
        """执行一次状态迁移。非法迁移抛 TransitionError（exit 3）。"""
        with FileLock(self.run_dir / RUN_LOCK_FILE, holder=actor):
            state = self.load_state()
            events = self.load_events()
            if state["event_seq"] != (events[-1]["seq"] if events else 0):
                raise ContractError(
                    f"run_state.event_seq({state['event_seq']}) 与事件日志尾部不一致，"
                    "状态可能被手工修改，拒绝继续"
                )
            current = state["state"]
            if from_state is not None and current != from_state:
                raise TransitionError(
                    f"前置状态不满足: 当前 {current!r}，事件 {event!r} 要求 {from_state!r}"
                )

            target = TRANSITIONS.get((current, event))
            if target is None and event in _WILDCARD_EVENTS:
                if current in TERMINAL_STATES or current in RECOVERABLE_STATES:
                    raise TransitionError(
                        f"状态 {current!r} 不允许事件 {event!r}（终态/恢复态只接受 resume）"
                    )
                target = _WILDCARD_EVENTS[event]
            if target is None and event == "resume":
                if current not in RECOVERABLE_STATES:
                    raise TransitionError(f"状态 {current!r} 不存在可恢复的阻塞记录")
                blocking = state.get("blocking") or {}
                target = blocking.get("from_state")
                if target not in STATES:
                    raise TransitionError(f"状态 {current!r} 缺少合法 blocking.from_state")
            if target is None:
                raise TransitionError(f"非法状态迁移: {current!r} --{event!r}--> ?")

            ts = now_iso()
            new_seq = (events[-1]["seq"] if events else 0) + 1
            append_event(self.events_path, {
                "run_id": state["run_id"],
                "event": event,
                "from_state": current,
                "to_state": target,
                "actor": actor,
                "ts": ts,
                "detail": detail or {},
            }, seq=new_seq)

            state["state"] = target
            state["event_seq"] = new_seq
            state["updated_at"] = ts
            if target in RECOVERABLE_STATES and current not in RECOVERABLE_STATES:
                state["blocking"] = {
                    "reason": (detail or {}).get("reason", event),
                    "from_state": current,
                    "at": ts,
                }
            elif event == "resume":
                state["blocking"] = None
            write_json_atomic(self.state_path, state)
            return state

    def update_state_fields(self, actor: str, **fields) -> dict:
        """run_state 非状态字段的唯一写入入口（持锁）；状态迁移必须走 transition()。"""
        forbidden = {"state", "event_seq", "blocking"} & set(fields)
        if forbidden:
            raise ContractError(
                f"字段 {sorted(forbidden)} 只能由 transition() 写入，拒绝旁路修改"
            )
        with FileLock(self.run_dir / RUN_LOCK_FILE, holder=actor):
            state = self.load_state()
            state.update(fields)
            state["updated_at"] = now_iso()
            write_json_atomic(self.state_path, state)
            return state


# ------------------------------------------------------------------ run create

def _next_run_id(artifact_root: Path, day: str) -> str:
    prefix = f"run-{day}-"
    used = [int(p.name[len(prefix):]) for p in artifact_root.glob(prefix + "*")
            if p.name[len(prefix):].isdigit()]
    return f"{prefix}{(max(used) + 1) if used else 1:04d}"


def resolve_target_skill(configured_path: str) -> Path:
    """配置 project.target_skill → 绝对路径（不要求存在；存在性由 snapshot 校验）。"""
    return Path(configured_path).expanduser().resolve()


def create_run(config_path: str | Path, run_id: str | None = None) -> tuple[Path, str]:
    """创建运行：配置校验 → 产物目录 → run_state / 事件日志。

    返回 (run_dir, "created" | "skipped_identical")。
    同一 run_id 已存在且配置哈希一致 → 幂等跳过；不一致 → ContractError。
    """
    cfg = load_config(config_path)
    validate_config(cfg)

    artifact_root = Path(cfg["project"]["artifact_root"]).expanduser()
    artifact_root.mkdir(parents=True, exist_ok=True)
    if run_id is None:
        run_id = _next_run_id(artifact_root, datetime.now().strftime("%Y%m%d"))
    run_dir = artifact_root / run_id

    ts = now_iso()
    config_fingerprint = sha256_canonical_json(cfg)

    if run_dir.exists():
        existing = load_json(run_dir / CONFIG_SNAPSHOT_FILE)
        if existing.get("config_sha256") == config_fingerprint:
            return run_dir, "skipped_identical"
        raise ContractError(
            f"run_id {run_id} 已存在且配置哈希不一致，拒绝重复创建不同配置"
        )

    run_dir.mkdir(parents=True)
    write_json_atomic(run_dir / CONFIG_SNAPSHOT_FILE, {
        "config_sha256": config_fingerprint,
        "source_path": str(Path(config_path).resolve()),
        "captured_at": ts,
        "config": cfg,
    })

    skill_root = resolve_target_skill(cfg["project"]["target_skill"])
    skill_name = skill_root.name or "target-skill"

    append_event(run_dir / EVENT_LOG_FILE, {
        "run_id": run_id, "event": "run_create", "from_state": None,
        "to_state": "created", "actor": CREATED_BY, "ts": ts,
        "detail": {"config_sha256": config_fingerprint},
    }, seq=1)

    state = {
        "schema_version": "1.0.0",
        "run_id": run_id,
        "created_by": CREATED_BY,
        "created_at": ts,
        "updated_at": ts,
        "state": "created",
        "event_seq": 1,
        "target_skill": {"name": skill_name, "path": str(skill_root)},
        "recipe": cfg["evaluation"]["recipe"],
        # current / best / live 三者分离（v0.12 §1）：snapshot 后
        # current=live=baseline；候选通过门禁后 best 更新；
        # live 只有受控发布后才变化（MVP 只写回执，不自动改文件）。
        "current_skill": None,
        "best_skill": None,
        "live_skill": None,
        "baseline_analysis_eval_id": None,
        "artifact_root": str(run_dir),
        "blocking": None,
        "upstream": {},
    }
    write_json_atomic(run_dir / RUN_STATE_FILE, state)

    # 建目录即校验 schema，防止骨架期写入非法产物
    validate(load_json(run_dir / RUN_STATE_FILE), load_schema("run_state.schema.json"))
    return run_dir, "created"


def git_state(repo_root: Path, path_in_repo: str) -> tuple[str | None, bool | None]:
    """读取目标技能的 git commit / dirty；非 git 仓库返回 (None, None)。"""
    try:
        commit = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        dirty = bool(subprocess.run(
            ["git", "-C", str(repo_root), "status", "--porcelain", "--", path_in_repo],
            capture_output=True, text=True, check=True,
        ).stdout.strip())
        return commit, dirty
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None, None
