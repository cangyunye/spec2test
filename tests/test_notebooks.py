"""需求记事本：业务线 / 时间线 / 可选拷问对话与方案 / 新建会话注入回链。"""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from devflow import notebooks as nb
from web.server import app

VALID_PLAN = """# 退款审批方案

## 背景与目标
退款金额超过阈值时增加主管审批，降低资金风险。

## 范围与非目标
覆盖退款审批；不涉及结算流程改造。

## 需求变更
新增：退款单提交后进入待主管审批状态。

## 验收标准
- 超过阈值的退款单不能直接完成，需主管审批通过后执行。
- 审批驳回后退款单保持未退款并记录原因。

## 约束与风险
审批人离线时需超时升级；历史数据不回填。

## 实施任务
1. 新增审批状态与表字段
2. 接入审批接口与页面
"""


class TestStore:
    def test_line_auto_id_and_entries_timeline_desc(self, tmp_path, monkeypatch):
        root = tmp_path / "nb"
        line = nb.save_line("", name="Payment Line", description="支付业务", body="长期约束：幂等", root=root)
        assert line["id"] == "payment-line"
        line2 = nb.save_line("", name="Payment Line", root=root)
        assert line2["id"] == "payment-line-2"

        ticks = iter(["2026-12-17T10:00:00.000+08:00", "2026-12-17T11:00:00.000+08:00"])
        monkeypatch.setattr(nb, "_now", lambda: next(ticks))
        e1 = nb.create_entry(line["id"], title="旧需求", note="笔记一", root=root)
        e2 = nb.create_entry(line["id"], title="新需求", note="## 标题\n笔记二", change_type="change", root=root)
        entries = nb.get_line(line["id"], root=root)["entries"]
        assert [e["id"] for e in entries] == [e2["id"], e1["id"]]
        assert entries[0]["change_type"] == "change"
        assert entries[0]["has_note"] and not entries[0]["has_plan"]
        assert "笔记二" in entries[0]["preview"]

    def test_entry_update_plan_link_and_delete(self, tmp_path):
        root = tmp_path / "nb"
        line = nb.save_line("refund", name="退款", root=root)
        e = nb.create_entry(line["id"], title="t", note="n", root=root)
        upd = nb.update_entry(line["id"], e["id"], title="t2", note="n2", plan=VALID_PLAN, root=root)
        assert upd["title"] == "t2" and upd["note"] == "n2"
        assert upd["has_plan"] and upd["plan_check"]["ok"]
        upd2 = nb.update_entry(line["id"], e["id"], plan="", root=root)
        assert not upd2["has_plan"]

        entry = nb.update_entry(line["id"], e["id"], plan=VALID_PLAN, root=root)
        content = nb.resolve_ref_content(f"{line['id']}/{e['id']}", root=root)[1]
        assert content == entry["plan"]

        nb.link_session(line["id"], e["id"], "w-abc", root=root)
        nb.link_session(line["id"], e["id"], "w-abc", root=root)
        linked = nb.get_entry(line["id"], e["id"], root=root)
        assert [s["thread_id"] for s in linked["sessions"]] == ["w-abc"]

        assert nb.delete_entry(line["id"], e["id"], root=root)
        assert not nb.get_line(line["id"], root=root)["entries"]
        assert nb.delete_line(line["id"], root=root)
        assert nb.list_lines(root=root) == []

    def test_entry_links_backlinks_and_broken(self, tmp_path):
        root = tmp_path / "nb"
        old_line = nb.save_line("user-auth", name="用户鉴权", root=root)
        old = nb.create_entry(old_line["id"], title="旧登录流程", note="旧笔记", root=root)
        new_line = nb.save_line("order", name="订单", root=root)
        ref = f"{old_line['id']}/{old['id']}"
        new = nb.create_entry(
            new_line["id"], title="新功能", root=root,
            note=f"参考 [{old['title']}](notebook:{ref}) 和 [坏链](notebook:no-such-line/no-entry)",
        )
        entry = nb.get_entry(new_line["id"], new["id"], root=root)
        assert [l["ref"] for l in entry["links"]] == [ref, "no-such-line/no-entry"]
        assert entry["links"][0]["exists"] and entry["links"][0]["target_title"] == "旧登录流程"
        assert not entry["links"][1]["exists"]
        old_entry = nb.get_entry(old_line["id"], old["id"], root=root)
        assert [b["ref"] for b in old_entry["backlinks"]] == [f"{new_line['id']}/{new['id']}"]
        assert old_entry["backlinks"][0]["line_name"] == "订单"
        # 链接去重；非法格式忽略
        assert nb.extract_links(f"[a](notebook:{ref}) [b](notebook:{ref}) [c](notebook:../bad)") == [
            {"ref": ref, "title": "a"}
        ]

    def test_ref_validation_and_empty_content(self, tmp_path):
        root = tmp_path / "nb"
        line = nb.save_line("refund", name="退款", root=root)
        e = nb.create_entry(line["id"], title="空条目", note="", root=root)
        with pytest.raises(ValueError):
            nb.resolve_ref_content(f"{line['id']}/{e['id']}", root=root)
        with pytest.raises(ValueError):
            nb.parse_ref("../evil/x")
        with pytest.raises(ValueError):
            nb.parse_ref("no-slash")
        # 无方案时注入原始笔记
        nb.update_entry(line["id"], e["id"], note="只有自然语言笔记", root=root)
        assert nb.resolve_ref_content(f"{line['id']}/{e['id']}", root=root)[1] == "只有自然语言笔记"


class TestPlanValidation:
    def test_valid_plan_numbered_headings_accepted(self):
        check = nb.validate_plan(VALID_PLAN.replace("## 验收标准", "## 4. 验收标准"))
        assert check == {"ok": True, "missing": [], "placeholders": []}

    def test_missing_and_placeholder_reported(self):
        check = nb.validate_plan("## 背景与目标\nTODO 补充\n## 验收标准\n\n")
        assert not check["ok"]
        assert "范围与非目标" in check["missing"]
        assert "验收标准" in check["missing"]
        assert "背景与目标" in check["placeholders"]

    def test_empty_plan_missing_all(self):
        check = nb.validate_plan("")
        assert check["missing"] == list(nb.PLAN_SECTIONS)


class TestWebApi:
    def test_line_entry_flow_and_session_link(self):
        tid = f"w-nb-{uuid.uuid4().hex[:8]}"
        with TestClient(app) as c:
            r = c.post("/api/notebooks/lines", json={"name": "支付业务线", "description": "支付", "body": "背景"})
            assert r.status_code == 200
            line = r.json()["line"]
            lid = line["id"]

            r = c.post(f"/api/notebooks/lines/{lid}/entries", json={
                "title": "退款审批", "note": "退款需要主管审批", "change_type": "change",
            })
            assert r.status_code == 200
            eid = r.json()["entry"]["id"]

            r = c.put(f"/api/notebooks/lines/{lid}/entries/{eid}", json={
                "title": "退款审批 v2", "plan": VALID_PLAN,
            })
            assert r.status_code == 200
            assert r.json()["entry"]["plan_check"]["ok"]

            listing = c.get("/api/notebooks").json()
            target = next(l for l in listing["lines"] if l["id"] == lid)
            assert target["entries"][0]["has_plan"] and target["entries"][0]["title"] == "退款审批 v2"

            r = c.post("/api/sessions", json={
                "thread_id": tid, "notebook_ref": f"{lid}/{eid}", "artifacts_auto": False,
            })
            assert r.status_code == 200
            assert r.json()["notebook_text"].startswith("# 退款审批方案")
            entry = c.get(f"/api/notebooks/lines/{lid}/entries/{eid}").json()["entry"]
            assert [s["thread_id"] for s in entry["sessions"]] == [tid]

            # 非法/为空引用拒绝建会话
            r = c.post("/api/sessions", json={"thread_id": tid + "-bad", "notebook_ref": "no-such/x"})
            assert r.status_code == 400
            e2 = c.post(f"/api/notebooks/lines/{lid}/entries", json={"title": "空", "note": ""}).json()["entry"]
            r = c.post("/api/sessions", json={"thread_id": tid + "-empty", "notebook_ref": f"{lid}/{e2['id']}"})
            assert r.status_code == 400

            # 删除条目 / 业务线
            assert c.delete(f"/api/notebooks/lines/{lid}/entries/{e2['id']}").status_code == 200
            assert c.delete(f"/api/notebooks/lines/{lid}").status_code == 200
            assert c.get(f"/api/notebooks/lines/{lid}").status_code == 404

    def test_chat_and_generate_plan_endpoints(self, monkeypatch):
        import devflow.llm_client as llc

        calls = []

        async def fake_invoke_text(system_prompt, user_prompt, *, chat_history=None, meta=None, **kw):
            calls.append((system_prompt, user_prompt, list(chat_history or [])))
            if "需求方案整理专家" in system_prompt:
                return "```markdown\n" + VALID_PLAN + "\n```"
            return "请问验收标准里，审批通过后的状态是什么？推荐答案：已退款。"

        monkeypatch.setattr(llc, "invoke_text", fake_invoke_text)
        with TestClient(app) as c:
            lid = c.post("/api/notebooks/lines", json={"name": "chat-line"}).json()["line"]["id"]
            eid = c.post(f"/api/notebooks/lines/{lid}/entries", json={
                "title": "退款", "note": "退款要审批",
            }).json()["entry"]["id"]

            r = c.post(f"/api/notebooks/lines/{lid}/entries/{eid}/chat", json={"message": "帮我看看还缺什么"})
            assert r.status_code == 200
            body = r.json()
            assert body["mock"] is False
            assert "推荐答案" in body["reply"]
            assert [m["role"] for m in body["chat"]] == ["user", "assistant"]
            assert "退款要审批" in calls[0][0]  # 笔记作为上下文进系统提示

            r = c.post(f"/api/notebooks/lines/{lid}/entries/{eid}/chat", json={"message": "状态是已退款"})
            assert r.status_code == 200
            # 第二轮把历史对话带上
            assert len(calls[1][2]) == 2

            r = c.post(f"/api/notebooks/lines/{lid}/entries/{eid}/plan")
            assert r.status_code == 200
            out = r.json()
            assert out["plan_check"]["ok"] and not out["mock"]
            assert out["plan"].startswith("# 退款审批方案")
            assert not out["plan"].startswith("```")
            entry = c.get(f"/api/notebooks/lines/{lid}/entries/{eid}").json()["entry"]
            assert entry["plan"] == out["plan"]
            # 条目索引与内链写法进入提示词
            assert "notebook:" in calls[0][0]
            assert f"{lid}/{eid}" not in calls[0][0]  # 索引排除自身
            assert entry["links"] == [] and entry["backlinks"] == []

    def test_line_update_and_error_routes(self):
        with TestClient(app) as c:
            lid = c.post("/api/notebooks/lines", json={
                "name": "初始", "description": "d1", "body": "b1",
            }).json()["line"]["id"]

            r = c.get(f"/api/notebooks/lines/{lid}")
            assert r.status_code == 200 and r.json()["line"]["name"] == "初始"

            r = c.put(f"/api/notebooks/lines/{lid}", json={
                "name": "更新后", "description": "d2", "body": "b2",
            })
            assert r.status_code == 200
            line = r.json()["line"]
            assert line["name"] == "更新后" and line["description"] == "d2" and "b2" in line["body"]

            # 非法 id / 不存在的业务线 / 不存在的条目 / 空对话消息
            assert c.put("/api/notebooks/lines/-bad", json={"name": "x"}).status_code == 400
            assert c.put("/api/notebooks/lines/no-such-line", json={"name": "x"}).status_code == 404
            assert c.get("/api/notebooks/lines/no-such-line").status_code == 404
            assert c.post(f"/api/notebooks/lines/{lid}/entries", json={
                "title": "t", "note": "n",
            }).status_code == 200
            assert c.post(f"/api/notebooks/lines/{lid}/entries/no-such/chat", json={
                "message": "hi",
            }).status_code == 404
            eid = c.post(f"/api/notebooks/lines/{lid}/entries", json={
                "title": "t2", "note": "n2",
            }).json()["entry"]["id"]
            assert c.post(f"/api/notebooks/lines/{lid}/entries/{eid}/chat", json={
                "message": "   ",
            }).status_code == 400
            assert c.delete(f"/api/notebooks/lines/{lid}").status_code == 200
