"""Web UI 端到端测试（Playwright + 真实 uvicorn + Mock Provider）。

覆盖前端核心交互，不依赖真实 Agent / 网络：
  1. 启动、五区导航、新建任务空态、暗/亮主题切换
  2. 环境与代码源：环境文档最小表单「整理并检查」+ 保存、代码仓库保存
  3. 需求记事本：新建业务线 → 新建条目 → 手写方案校验 → 新建任务选择注入输入框
  4. 测试资产页与任务页：打开任务 → 交付文档预览（页签/全屏/Esc）→ 删除任务
  5. Runbook 沉淀弹窗：验收完成卡片入口 → 业务选择 → 预览 → 确认写入

运行前需安装 Playwright 与 Chromium：
  uv pip install playwright && python3 -m playwright install chromium
缺少 playwright 或浏览器时整文件跳过，不影响常规单测。
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
expect = pw.expect
sync_playwright = pw.sync_playwright

pytestmark = pytest.mark.playwright

ROOT = Path(__file__).resolve().parent.parent

PLAN_MD = """# 退款审批方案

## 背景与目标
退款金额超过阈值时增加主管审批，降低资金风险。

## 范围与非目标
覆盖退款审批；不涉及结算流程改造。

## 需求变更
新增：退款单提交后进入待主管审批状态。

## 验收标准
- 超过阈值的退款单不能直接完成，需主管审批通过后执行。

## 约束与风险
审批人离线时需超时升级；历史数据不回填。

## 实施任务
1. 新增审批状态与表字段
2. 接入审批接口与页面
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(url: str, *, method: str = "GET", payload: dict | None = None) -> dict:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


@pytest.fixture(scope="module")
def live_server(tmp_path_factory):
    """隔离数据目录的 Mock 模式 Web 服务（子进程 uvicorn）。"""
    root = tmp_path_factory.mktemp("web-e2e")
    port = _free_port()
    env = os.environ.copy()
    # 隐藏本机 Agent 二进制：所有 LLM 调用走 Mock 兜底，测试保持离线/快速
    env["PATH"] = "/usr/bin:/bin"
    env.update({
        "DEVFLOW_PROVIDERS": "mock",
        "LLM_USE_MOCK_FALLBACK": "1",
        "DEVFLOW_STARTUP_AGENT_CHECK": "0",
        "CHECKPOINT_SQLITE_PATH": str(root / "checkpoints.db"),
        "ARTIFACTS_DIR": str(root / "artifacts"),
        "DEVFLOW_CHECKLIST_ROOT": str(root / "checklist"),
        "DEVFLOW_CASE_LIBRARY_ROOT": str(root / "case_library"),
        "DEVFLOW_ENVIRONMENTS_ROOT": str(root / "environments"),
        "DEVFLOW_REPOS_ROOT": str(root / "repos"),
        "DEVFLOW_NOTEBOOKS_ROOT": str(root / "notebooks"),
        "DEVFLOW_ARTIFACTS_AUTO": "1",
        "DEVFLOW_DIAGRAM_MODE": "mermaid",
    })
    log_path = root / "uvicorn.log"
    log_file = open(log_path, "wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "web.server:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "warning"],
        cwd=str(ROOT), env=env, stdout=log_file, stderr=subprocess.STDOUT,
    )
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20
    try:
        while True:
            if proc.poll() is not None:
                log_file.close()
                raise RuntimeError(f"uvicorn 提前退出：\n{log_path.read_text(errors='replace')[-2000:]}")
            try:
                _http_json(base_url + "/api/health")
                break
            except Exception:
                if time.monotonic() > deadline:
                    raise RuntimeError(f"uvicorn 启动超时：\n{log_path.read_text(errors='replace')[-2000:]}")
                time.sleep(0.2)
        yield {"url": base_url, "root": root, "env": env}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        log_file.close()


@pytest.fixture(scope="module")
def browser():
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Exception as e:  # noqa: BLE001 - 浏览器未安装时跳过而非失败
                pytest.skip(f"Chromium 不可用（请运行 playwright install chromium）: {e}")
            yield browser
            browser.close()
    except Exception as e:  # noqa: BLE001 - 环境缺浏览器依赖
        pytest.skip(f"Playwright 启动失败: {e}")


@pytest.fixture()
def page(browser):
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    pg = context.new_page()
    errors: list[str] = []
    pg.on("pageerror", lambda exc: errors.append(str(exc)))
    yield pg
    context.close()
    assert not errors, f"页面存在未捕获 JS 错误: {errors}"


def _goto(page, server) -> None:
    page.goto(server["url"], wait_until="networkidle")
    expect(page.locator("#healthText")).to_have_text("Mock 演示模式", timeout=15000)
    expect(page.locator("#workbenchView")).to_be_visible()


def test_boot_navigation_theme_and_empty_task(page, live_server):
    _goto(page, live_server)

    expect(page.locator("#navWorkbench")).to_contain_text("工作台")
    expect(page.locator("#navTasks")).to_contain_text("任务")
    expect(page.locator("#navAssets")).to_contain_text("清单与用例")
    expect(page.locator("#navNotebook")).to_contain_text("需求记事本")
    expect(page.locator("#navEnv")).to_contain_text("环境与代码源")

    for nav, view in (("#navTasks", "#tasksView"), ("#navAssets", "#assetsView"),
                      ("#navEnv", "#envView"), ("#navNotebook", "#notebookView"),
                      ("#navWorkbench", "#workbenchView")):
        page.click(nav)
        expect(page.locator(view)).to_be_visible()
        expect(page.locator(view)).not_to_have_class("workbench-view hidden")

    # 暗 / 亮主题切换并持久化
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    page.click("#btnTheme")
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    assert page.evaluate("localStorage.getItem('df-theme')") == "dark"
    page.click("#btnTheme")
    expect(page.locator("html")).to_have_attribute("data-theme", "light")

    # 新建任务：进入任务详情空态，底部输入区显示新建任务前置选择
    page.click("#wbNewTask")
    expect(page.locator("#taskTitle")).to_have_text("新任务")
    expect(page.locator("#composer")).to_be_visible()
    expect(page.locator("#newTaskSetup")).to_be_visible()
    expect(page.locator("#feedEmpty")).to_contain_text("从一段需求，到一组测试场景")


def test_environment_and_repo_management_ui(page, live_server):
    _goto(page, live_server)
    page.click("#navEnv")
    expect(page.locator("#envBody")).to_contain_text("部署环境文档（全局）")

    page.fill("#envEditId", "qa-e2e")
    page.fill("#envEditName", "订单测试环境 E2E")
    page.fill("#envEditText", "Windows 测试机 ssh 10.0.0.9；Web http://10.0.0.9:8080/order；MySQL 测试库 order_test")
    page.get_by_role("button", name="✦ 整理并检查").click()
    expect(page.locator("#envEditHint")).to_contain_text("可直接保存", timeout=15000)

    page.get_by_role("button", name="保存环境").click()
    expect(page.locator("#toasts")).to_contain_text("环境已保存", timeout=10000)
    expect(page.locator("#envBody")).to_contain_text("订单测试环境 E2E")
    expect(page.locator("#envBody")).to_contain_text("qa-e2e")

    page.click("#envTabRepos")
    page.fill("#repoEditId", "order-web-e2e")
    page.fill("#repoEditName", "订单前端 E2E")
    page.fill("#repoEditGit", "https://example.com/order-web.git")
    page.get_by_role("button", name="保存仓库").click()
    expect(page.locator("#toasts")).to_contain_text("仓库已保存", timeout=10000)
    expect(page.locator("#envBody")).to_contain_text("订单前端 E2E")
    expect(page.locator("#envBody")).to_contain_text("example.com/order-web.git")


def test_notebook_plan_and_inject_to_new_task(page, live_server):
    _goto(page, live_server)
    page.click("#navNotebook")
    expect(page.locator("#notebookView")).to_be_visible()

    page.click("#nbNewLine")
    page.locator('#nbLineForm input[placeholder="业务线名称（必填）"]').fill("支付业务线 E2E")
    page.locator('#nbLineForm input[placeholder="一句话说明（可选）"]').fill("支付相关需求")
    page.locator('#nbLineForm textarea').fill("长期约束：退款金额幂等")
    page.locator("#nbLineForm").get_by_role("button", name="保存", exact=True).click()
    expect(page.locator("#toasts")).to_contain_text("业务线已保存", timeout=10000)
    expect(page.locator("#nbLineList")).to_contain_text("支付业务线 E2E")

    page.get_by_role("button", name="＋ 新建需求条目").click()
    page.locator('#nbMain input.nb-input').fill("退款审批 E2E")
    page.locator('#nbMain textarea.nb-textarea').fill("# 退款审批\n退款金额超过阈值时需主管审批。")
    page.get_by_role("button", name="创建条目").click()

    plan = page.locator("#nbPlan")
    expect(plan).to_be_visible(timeout=10000)
    plan.fill(PLAN_MD)
    page.get_by_role("button", name="校验并保存").click()
    expect(page.locator("#nbPlanHint")).to_contain_text("六个必备章节齐全", timeout=10000)

    # 新建任务时选择需求记事本条目：方案自动填入输入框
    page.click("#navWorkbench")
    page.click("#wbNewTask")
    page.wait_for_function(
        "() => [...document.querySelectorAll('#fNotebook option')]"
        ".some((o) => o.textContent.includes('退款审批 E2E'))",
        timeout=10000,
    )
    value = page.evaluate(
        "() => [...document.querySelectorAll('#fNotebook option')]"
        ".find((o) => o.textContent.includes('退款审批 E2E')).value"
    )
    page.select_option("#fNotebook", value)
    expect(page.locator("#chatInput")).to_have_value(re.compile("退款审批方案"), timeout=10000)
    expect(page.locator("#toasts")).to_contain_text("已载入需求记事本", timeout=10000)


def test_task_open_doc_preview_and_delete(page, live_server):
    tid = f"w-pw-docs-{uuid.uuid4().hex[:8]}"
    _http_json(live_server["url"] + "/api/sessions", method="POST", payload={
        "thread_id": tid,
        "artifacts_auto": False,
        "set_fields": ["project_context=文档预览演示任务"],
    })
    _goto(page, live_server)

    page.click("#navTasks")
    expect(page.locator("#tasksView")).to_be_visible()
    row = page.locator("#tasksBody .wb-row", has_text="文档预览演示任务")
    expect(row).to_be_visible(timeout=10000)
    row.click()

    expect(page.locator("#taskHeader")).to_be_visible()
    expect(page.locator("#composer")).to_be_visible()
    expect(page.locator("#btnTaskDocs")).to_be_visible()
    page.click("#btnTaskDocs")
    expect(page.locator("#docDrawer")).to_be_visible()
    expect(page.locator("#docTabs button")).to_have_count(4)

    page.locator("#docTabs button", has_text="设计方案").click()
    page.wait_for_function(
        "() => { const el = document.querySelector('#docBody');"
        " return el && el.innerText.trim().length > 20; }",
        timeout=10000,
    )
    expect(page.locator("#docBody")).not_to_contain_text("加载交付文档")

    page.click("#btnDocFullscreen")
    expect(page.locator("#docDrawer")).to_have_class(re.compile(r"fullscreen"))
    page.keyboard.press("Escape")
    expect(page.locator("#docDrawer")).to_be_hidden()

    # 测试资产页：清单库 / 用例库页签可切换
    page.click("#navAssets")
    expect(page.locator("#assetsView")).to_be_visible()
    page.click("#assetTabCases")
    expect(page.locator("#assetCasesActions")).to_be_visible()
    expect(page.locator("#assetBody")).not_to_contain_text("加载失败", timeout=10000)

    # 任务页删除（两段确认）
    page.click("#navTasks")
    row = page.locator("#tasksBody .wb-row", has_text="文档预览演示任务")
    del_btn = row.locator(".wb-del")
    del_btn.click()
    expect(del_btn).to_have_text("确认删除")
    del_btn.click()
    expect(page.locator("#tasksBody .wb-row", has_text="文档预览演示任务")).to_have_count(0, timeout=10000)


def test_runbook_modal_ui(page, live_server, tmp_path):
    """任务已完成且未「暂不」沉淀时，验收建议卡可走通 Runbook 预览 → 确认写入。"""
    tid = "w-rb-demo"
    preview_md = (
        "---\nschema: 1\nbusiness: payment/refund\nenv_id: env1\n---\n\n"
        "## setup\n\n## operation\n- 调用退款接口 "
        "<!-- src=thread:w-rb-demo status=unverified evidence='发起退款' -->\n\n## teardown\n"
    )
    committed: list[dict] = []

    def fulfill_json(route, data):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(data, ensure_ascii=False))

    page.route(f"**/api/sessions/{tid}", lambda route: fulfill_json(route, {
        "thread_id": tid,
        "stage": "done",
        "next": [],
        "running": False,
        "resumable": False,
        "last_seq": 0,
        "values": {
            "requirement": {"project_context": "Runbook 演示任务"},
            "test_report": {
                "run": {"executed": True, "passed": 1, "failed": 0},
                "test_cases": [{"case_id": "TC-001", "title": "退款成功",
                                "steps": ["发起退款"], "expected": "退款成功"}],
            },
            "adopted_cases": ["TC-001"],
            "messages": [],
            "notices": [],
        },
    }))
    page.route(f"**/api/sessions/{tid}/history", lambda route: fulfill_json(route, {"steps": [], "running": False}))
    page.route(f"**/api/sessions/{tid}/checklist-tree", lambda route: fulfill_json(route, {
        "root": str(live_server["root"] / "checklist"),
        "tree": [{"rel_dir": "payment/refund", "name": "退款", "description": "退款业务",
                  "keywords": ["退款"], "has_checklist": True, "item_count": 1, "children": []}],
    }))
    page.route(f"**/api/sessions/{tid}/runbook/distill", lambda route: fulfill_json(route, {
        "preview": {
            "rel_dir": "payment/refund", "env_id": "env1",
            "filename": "runbook.env1.md", "runbook_md": preview_md,
            "new_steps": 1, "dropped_steps": 0, "existing": "none", "diffs": [],
        },
    }))

    def on_commit(route):
        committed.append(route.request.post_data_json or {})
        fulfill_json(route, {"written": [str(tmp_path / "runbook.env1.md")], "root": str(tmp_path)})

    page.route(f"**/api/sessions/{tid}/runbook/commit", on_commit)

    page.goto(live_server["url"], wait_until="networkidle")
    expect(page.locator("#healthText")).to_have_text("Mock 演示模式", timeout=15000)
    page.evaluate(f"openSession('{tid}')")

    expect(page.locator("#feed")).to_contain_text("沉淀建议", timeout=10000)
    page.get_by_role("button", name="⚙ 沉淀业务线路").click()
    expect(page.locator("#runbookModal")).to_be_visible()

    # 先不选业务点归纳：提示先选业务/新建
    page.get_by_role("button", name="✦ 归纳预览").click()
    expect(page.locator("#runbookHint")).to_contain_text("请先选择业务类型")

    page.locator("#runbookBody select").first.select_option("payment/refund")
    page.get_by_role("button", name="✦ 归纳预览").click()
    expect(page.locator("#btnRunbookCommit")).to_be_visible(timeout=10000)
    ta = page.locator("#runbookBody textarea").last
    expect(ta).to_have_value(re.compile("调用退款接口"))

    page.get_by_role("button", name="✓ 确认写入 runbook").click()
    expect(page.locator("#runbookModal")).to_be_hidden(timeout=10000)
    expect(page.locator("#toasts")).to_contain_text("已写入业务线路")
    assert committed and committed[0]["rel_dir"] == "payment/refund"
    assert committed[0]["env_id"] == "env1"
    assert "调用退款接口" in committed[0]["runbook_md"]
