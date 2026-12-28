"""Heterogeneous dual-agent orchestration runner for Simjecture turns.

Supports three collaboration modes across two independently configured agents:
  1. adversarial    : Generate -> Critique -> Revise (1..5 rounds)
  2. parallel_judge : Independent parallel runs -> Judge synthesis
  3. pipeline       : Frontend (derivation/design) -> Backend (code/run) -> Review (verify/conclude)
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from .web.workspace_io import SWARM_MODES, swarm_coordination_prompt
from .workspace_paths import emit

_PREFERENCE_LIMIT = 2000


def _preference_text(preferences: object, slot: str) -> str:
    value = preferences.get(slot) if isinstance(preferences, dict) else None
    if not isinstance(value, str):
        return ""
    # Match textarea maxlength (UTF-16 code units) without splitting an emoji.
    raw = value[:_PREFERENCE_LIMIT].encode("utf-16-le", errors="ignore")
    text = raw[: 2 * _PREFERENCE_LIMIT].decode("utf-16-le", errors="ignore")
    return text.replace("\x00", "").strip()


def collaboration_options(raw: dict[str, Any]) -> dict[str, Any]:
    """Keep only recognized controls in the turn record and validate before spawning."""
    mode = raw.get("mode", "adversarial")
    if mode not in ("adversarial", "parallel_judge", "pipeline"):
        raise ValueError("Unknown collaboration mode")
    result: dict[str, Any] = {"enabled": True, "mode": mode}
    for name, defaults in (
        ("adversarial", {"first": "1"}),
        ("parallel", {"judge": "2"}),
        ("pipeline", {"frontend": "1", "backend": "2", "review": "1"}),
    ):
        source = raw.get(name, {})
        if not isinstance(source, dict):
            raise ValueError("Invalid collaboration settings")
        result[name] = {}
        for role, default in defaults.items():
            slot = str(source.get(role, default))
            if slot not in ("1", "2"):
                raise ValueError("Choose Agent 1 or Agent 2")
            result[name][role] = slot
    rounds = raw.get("adversarial", {}).get("rounds", 2)
    if str(rounds) not in ("1", "2", "3", "4", "5"):
        raise ValueError("Choose between one and five review rounds")
    result["adversarial"]["rounds"] = int(rounds)
    preferences = {
        slot: value
        for slot in ("1", "2")
        if (value := _preference_text(raw.get("preferences"), slot))
    }
    if preferences:
        result["preferences"] = preferences
    return result


def _preference_block(preferences: object, slot: str) -> str:
    text = _preference_text(preferences, slot)
    if not text:
        return ""
    return (
        f"\n\n【用户给智能体 {slot} 的偏好】\n"
        "请在符合当前任务和阶段职责的前提下遵循以下偏好，无需复述。\n"
        f"{text}\n"
        "【偏好结束】"
    )


def _run_stage(
    *,
    slot: str,
    stage_index: int,
    stage_title: str,
    connection_path: str,
    prompt_text: str,
    cwd: str,
    workspace: str,
    project: str,
    turn_dir: Path,
) -> str:
    stage_dir = turn_dir / f"dual-stage-{stage_index}"
    stage_dir.mkdir()
    stage_prompt = stage_dir / "prompt.txt"
    stage_prompt.write_text(prompt_text, encoding="utf-8")
    emit("status", message=f"多智能体协同 · {stage_title} 运行中…")

    cmd = [
        sys.executable,
        "-m",
        "conjecture_solver.workspace_agent",
        "--provider-config",
        connection_path,
        "--session-dir",
        str(stage_dir),
        "--prompt-file",
        str(stage_prompt),
        "--cwd",
        cwd,
        "--workspace",
        workspace,
        "--project",
        project,
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env={**os.environ, "SIMJECTURE_DUAL_COORDINATOR": f"{project}/{turn_dir.name}/{slot}"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    failed = False
    final_result = ""
    assert proc.stdout is not None
    for raw_line in proc.stdout:
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        ev_type = event.get("type")
        if ev_type == "result":
            failed = bool(event.get("is_error") or event.get("subtype") == "error")
            final_result = str(event.get("result") or "")
        elif ev_type == "status" and event.get("message"):
            emit("status", message=f"[{stage_title}] {event['message']}")

    code = proc.wait()
    if failed or code or not final_result.strip():
        reason = final_result.strip() if failed else ""
        raise RuntimeError(f"{stage_title} 失败（退出码 {code}）：{reason or '未收到有效结果'}")
    return final_result.strip()


def _format_transcript(mode_label: str, stages: list[tuple[str, str]], final_text: str) -> str:
    parts = [f"> **多智能体协同已完成** · {mode_label}\n"]
    if len(stages) > 1:
        for title, body in stages[:-1]:
            parts.append(f"<details>\n<summary>{title}</summary>\n\n{body}\n\n</details>\n")
    parts.append(final_text)
    return "\n\n".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run dual-agent collaboration turn")
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args(argv)

    try:
        cfg: dict[str, Any] = json.loads(args.config.read_text(encoding="utf-8"))
        base_prompt = Path(cfg["prompt_file"]).read_text(encoding="utf-8")
        cwd = str(cfg["cwd"])
        workspace = str(cfg["workspace"])
        project = str(cfg["project"])
        turn_dir = Path(cfg["turn_dir"])
        agents = {
            "1": cfg["agent1"],
            "2": cfg["agent2"],
        }
        dual = cfg["dual_agent"]
        mode = str(dual.get("mode") or "adversarial")
        preferences = dual.get("preferences")

        def run_for(which: str, idx: int, role_label: str, stage: str = "") -> tuple[str, str]:
            info = agents[which]
            title = f"{info['label']} · {role_label}"
            strategy = info.get("swarm_mode", "off")
            if strategy not in SWARM_MODES:
                raise ValueError("Unknown swarm mode")
            # Keep preferences local to this agent, before any quoted stage outputs.
            prompt_text = base_prompt + _preference_block(preferences, which)
            if stage:
                prompt_text += "\n\n" + stage
            if strategy != "off":
                prompt_text += "\n" + swarm_coordination_prompt(strategy)
            out = _run_stage(
                slot=which,
                stage_index=idx,
                stage_title=title,
                connection_path=str(info["connection"]),
                prompt_text=prompt_text,
                cwd=cwd,
                workspace=workspace,
                project=project,
                turn_dir=turn_dir,
            )
            return title, out

        stages: list[tuple[str, str]] = []

        if mode == "parallel_judge":
            judge = "1" if str(dual.get("parallel", {}).get("judge")) == "1" else "2"
            emit("status", message="模式 2 · 并行双盲：智能体 1 与智能体 2 正在独立作答…")
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(run_for, "1", 1, "独立作答 A")
                f2 = pool.submit(run_for, "2", 2, "独立作答 B")
                t1, out1 = f1.result()
                t2, out2 = f2.result()
            stages.extend([(t1, out1), (t2, out2)])

            judge_prompt = (
                "---\n"
                "【多智能体协同 · 仲裁阶段】\n"
                "以下是由两个智能体独立生成的候选方案。请你作为仲裁者：\n"
                "1. 对比两份方案的正确性、完整性与优缺点；\n"
                "2. 指出其中存在的漏洞或不一致之处；\n"
                "3. 融合双方优势，给出最终权威结论/方案。\n\n"
                f"### 候选方案 A（{t1}）\n{out1}\n\n"
                f"### 候选方案 B（{t2}）\n{out2}\n"
            )
            tj, final_out = run_for(judge, 3, "⚖️ 最终仲裁", judge_prompt)
            stages.append((tj, final_out))
            answer = _format_transcript(
                f"并行双盲 + 仲裁（仲裁者：{agents[judge]['label']}）", stages, final_out
            )

        elif mode == "pipeline":
            pipe = dual.get("pipeline") or {}
            front = "2" if str(pipe.get("frontend")) == "2" else "1"
            back = "2" if str(pipe.get("backend")) == "2" else "1"
            rev = "2" if str(pipe.get("review")) == "2" else "1"

            p1 = (
                "---\n"
                "【多智能体协同 · 阶段 1/3：前端（物理推导 / 方案设计）】\n"
                "请你专注于问题分析、物理/数学推导与实施方案设计，输出清晰、可执行的设计文档与步骤，供下一阶段的后端智能体实现。"
            )
            t1, out1 = run_for(front, 1, "📐 前端推导/方案", p1)
            stages.append((t1, out1))

            p2 = (
                "---\n"
                "【多智能体协同 · 阶段 2/3：后端（写代码 / 跑脚本）】\n"
                "请基于以下前端方案编写代码、运行实验/脚本并整理实际输出与结果：\n\n"
                f"### 前端方案（{t1}）\n{out1}\n"
            )
            t2, out2 = run_for(back, 2, "💻 后端编码/执行", p2)
            stages.append((t2, out2))

            p3 = (
                "---\n"
                "【多智能体协同 · 阶段 3/3：验收（审结果 / 写结论）】\n"
                "请对照原始需求、前端方案与后端执行结果，核查是否存在偏差或遗漏，并给出最终完整结论。\n\n"
                f"### 前端方案（{t1}）\n{out1}\n\n"
                f"### 后端执行结果（{t2}）\n{out2}\n"
            )
            t3, out3 = run_for(rev, 3, "✅ 验收总结", p3)
            stages.append((t3, out3))
            answer = _format_transcript(
                f"分工接力（{agents[front]['label']} → {agents[back]['label']} "
                f"→ {agents[rev]['label']}）",
                stages,
                out3,
            )

        else:
            adv = dual.get("adversarial") or {}
            first = "2" if str(adv.get("first")) == "2" else "1"
            second = "1" if first == "2" else "2"
            rounds = max(1, min(5, int(adv.get("rounds") or 2)))

            t0, prev_out = run_for(first, 0, "初始生成")
            stages.append((t0, prev_out))

            for r in range(1, rounds + 1):
                who = second if r % 2 == 1 else first
                if r % 2 == 1:
                    role_label = f"第 {r} 次对抗 · 挑刺审查"
                    next_prompt = (
                        "---\n"
                        f"【多智能体协同 · 第 {r}/{rounds} 次对抗（挑刺审查）】\n"
                        "请严格审视上一轮输出，找出其中的逻辑漏洞、边界条件遗漏、物理/数学错误或可优化之处，给出具体可执行的改进建议（若为最后一轮，请同时给出修正后的完整最终答案）：\n\n"
                        f"### 上一轮输出\n{prev_out}\n"
                    )
                else:
                    role_label = f"第 {r} 次对抗 · 修订完善"
                    next_prompt = (
                        "---\n"
                        f"【多智能体协同 · 第 {r}/{rounds} 次对抗（修订完善）】\n"
                        "请逐条审视上一轮的挑刺意见，采纳合理建议并修正原方案中的缺陷，输出更完善、可直接交付的完整答案：\n\n"
                        f"### 上一轮挑刺意见\n{prev_out}\n"
                    )
                tr, prev_out = run_for(who, r, role_label, next_prompt)
                stages.append((tr, prev_out))

            answer = _format_transcript(
                f"对抗迭代（先运行：{agents[first]['label']}，共 {rounds} 次对抗）",
                stages,
                prev_out,
            )

        emit("result", subtype="success", result=answer)
        return 0
    except Exception as error:
        emit("result", subtype="error", is_error=True, result=f"多智能体协同执行失败：{error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
