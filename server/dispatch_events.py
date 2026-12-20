"""Interpret typed replies without persisting private streamed thoughts or tool payloads."""
import json
import re


class DeepSeekStream:
    def __init__(self, expected):
        self.sid = expected
        self.answer = ""
        self.error = ""
        self.final = False
        self.failed_tool = False

    def feed(self, line):
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            return
        if not isinstance(item, dict):
            return
        kind = item.get("type")
        if kind in ("session", "final"):
            sid = item.get("sessionId")
            if not isinstance(sid, str) or not re.fullmatch(r"session-[a-zA-Z0-9_-]{1,160}", sid) or self.sid and self.sid != sid:
                self.error = "DeepSeek 会话标识不一致，请在原助手核对"
                return
            self.sid = sid
        if kind == "tool_result" and item.get("status") in ("failed","denied","rejected","error"):
            self.failed_tool = True
        if kind in ("error","approval_request","permission_request","user_input_request"):
            self.error = "DeepSeek 需要在原助手处理授权或错误，请核对原会话"
        if kind == "final":
            reason = item.get("reason") or {}
            if self.final or not isinstance(reason,dict) or reason.get("kind")!="completed":
                self.error = "DeepSeek 未正常结束，请在原助手核对"
                return
            self.final = True
            if isinstance(item.get("text"),str):
                self.answer = item["text"].strip()

    def result(self, rc):
        if rc or self.error or not self.answer:
            return False, "", "", self.error or "DeepSeek 未返回完整结果，请在原助手核对登录、权限和执行情况"
        if self.failed_tool and not self.answer.startswith(("HUB_", "```")):
            return False,self.sid,self.answer,"交付待核实，DeepSeek 报告了失败的工具调用，请核对执行结果。"
        return True, self.sid, self.answer, ""


def blocked(text):
    # A positive process exit means a response, never proof of a side effect.
    s = re.sub(r"[*#`>]", "", text).strip()
    if re.match(r"^HUB_BLOCKED\s*[:：]",s,re.I):
        return "本步未完成。" + re.split(r"[:：]",s,1)[1].strip()
    # Only flag an explicit negative delivery report. Mentioning an error in a
    # tutorial or in material for analysis must not assert that an action failed.
    if re.search(r"(?:随后|重试后|现已|最终|已恢复)[^\n。]{0,16}(?:完成|成功|通过)",s):
        return ""
    for line in s.splitlines():
        line=re.sub(r"^(?:处理结论|当前状态|结果|结论)[：:]\s*","",line.strip(" -"))
        if re.match(r"^(?:(?:本次|本轮|此轮|当前|我|目前|仍|该|目标|暂时)|(?:[^。！？：:\s]{0,18}(?:任务|文档|报告|操作|请求|文件|写入|交付)))?"
                    r"(?:暂未创建成功|未执行|无法完成本次|任务未完成|未能完成|未能交付|无法交付|未能创建|未创建成功|创建失败|上传失败|发送失败|写入失败|部署失败|缺少必要权限|权限不足|网络访问受限|I (?:could not|couldn't|was unable to) (?:complete|create|send|deliver|deploy|run))"
                    r"(?:[。，.！：:\s]|$)",line,re.I):
            return "交付待核实，请查看助手回复和实际结果。"
    return ""
