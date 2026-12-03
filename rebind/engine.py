from __future__ import annotations

import datetime as dt
from pathlib import Path
import re
import time
from urllib.parse import urlsplit, unquote
from typing import Callable

from .imap_codes import wait_for_code
from .models import RebindTask, RunOptions, TaskResult
from .proxies import ProxyCheckStopped, ProxyUnavailable, VerifiedProxy, _parse_candidate, acquire_verified_proxy
from .webmail import WebmailSession, open_webmail


MANAGE_PROOFS_URL = "https://account.live.com/proofs/manage/additional"
CHANGE_PASSWORD_URL = "https://account.live.com/password/Change"


class LoginNotConfirmed(RuntimeError):
    pass


class Stopped(RuntimeError):
    pass


class RebindEngine:
    def __init__(
        self,
        options: RunOptions,
        *,
        log: Callable[[str], None] | None = None,
        request_manual_code: Callable[[str], str] | None = None,
        stop_requested: Callable[[], bool] | None = None,
        on_new_proof_confirmed: Callable[[RebindTask], None] | None = None,
        on_proxy_verified: Callable[[str], None] | None = None,
        on_task_start: Callable[[RebindTask, int, int], None] | None = None,
    ) -> None:
        self.options = options
        self.log = log or (lambda _message: None)
        self.request_manual_code = request_manual_code or (lambda prompt: input(prompt))
        self.stop_requested = stop_requested or (lambda: False)
        self.on_new_proof_confirmed = on_new_proof_confirmed or (lambda _task: None)
        self.on_proxy_verified = on_proxy_verified or (lambda _ip: None)
        self.on_task_start = on_task_start or (lambda _task, _index, _total: None)
        self.old_webmail: WebmailSession | None = None
        self.new_webmail: WebmailSession | None = None
        self._challenge_uses_new_email: bool | None = None
        self._previous_proxy_ip: str = options.previous_proxy_ip

    def _check_stop(self) -> None:
        if self.stop_requested():
            raise Stopped("任务已停止。")

    @staticmethod
    def _now() -> str:
        return dt.datetime.now().astimezone().isoformat(timespec="seconds")

    @staticmethod
    def _safe_name(value: str) -> str:
        return re.sub(r"[^A-Za-z0-9_.-]+", "_", value)[:80]

    def _click_named(self, page, patterns: tuple[str, ...], timeout: int = 5_000) -> bool:
        deadline = time.monotonic() + max(0.2, timeout / 1000)
        while time.monotonic() < deadline:
            for pattern in patterns:
                rx = re.compile(pattern, re.I)
                for role in ("button", "link", "menuitem"):
                    locator = page.get_by_role(role, name=rx)
                    try:
                        for index in reversed(range(min(locator.count(), 12))):
                            item = locator.nth(index)
                            if item.is_visible():
                                try:
                                    item.click(timeout=min(2_000, timeout))
                                    return True
                                except Exception:
                                    continue
                    except Exception:
                        pass
                locator = page.get_by_text(rx)
                try:
                    for index in reversed(range(min(locator.count(), 12))):
                        item = locator.nth(index)
                        if item.is_visible():
                            try:
                                item.click(timeout=min(2_000, timeout))
                                return True
                            except Exception:
                                continue
                except Exception:
                    pass
            try:
                page.wait_for_timeout(200)
            except Exception:
                return False
        return False

    def _visible_input(self, page, selectors: tuple[str, ...]):
        for selector in selectors:
            locator = page.locator(selector)
            try:
                for index in range(min(locator.count(), 8)):
                    item = locator.nth(index)
                    if item.is_visible():
                        return item
            except Exception:
                pass
        return None

    @staticmethod
    def _press_enter(page) -> None:
        """Submit the current Microsoft step without using a stale locator.

        Microsoft replaces the form DOM immediately after a click.  Calling
        ``press`` on the input captured before that replacement can therefore
        wait for 30 seconds even though the page is already on the code step.
        The page keyboard targets the current document and avoids that race.
        """
        page.keyboard.press("Enter")

    def _new_proof_email_input(self, page, timeout_seconds: int = 15):
        """Resolve the add-backup-email field only on the expected Microsoft step."""
        deadline = time.monotonic() + timeout_seconds
        heading = re.compile(r"添加备用电子邮件地址|添加.*电子邮件地址|add (?:a |an )?(?:backup |alternate )?email address", re.I)
        selectors = (
            "input[type='email']", "input[name*='email' i]", "input[id*='email' i]",
            "input[aria-label*='email' i]", "input[placeholder*='@']",
            "input[placeholder*='邮箱']",
        )
        saw_step = False
        while time.monotonic() < deadline:
            self._check_stop()
            try:
                body = page.locator("body").inner_text(timeout=2_000)
                if heading.search(body):
                    saw_step = True
                    field = self._visible_input(page, selectors)
                    if field is not None:
                        return field
                    text_inputs = page.locator("input[type='text']:visible")
                    if text_inputs.count() == 1:
                        field = text_inputs.first
                        if (field.get_attribute("name") or "").lower() != "loginfmt":
                            return field
            except Exception:
                pass
            page.wait_for_timeout(300)
        if not saw_step:
            raise RuntimeError("未进入“添加备用电子邮件地址”页面；本行未提交新邮箱。")
        raise RuntimeError("“添加备用电子邮件地址”页面未出现可用输入框；本行未提交新邮箱。")

    def _fill_code(self, page, code: str) -> None:
        code = re.sub(r"\s+", "", code)
        inputs = page.locator("input:visible")
        candidates = []
        for index in range(min(inputs.count(), 12)):
            item = inputs.nth(index)
            try:
                kind = (item.get_attribute("type") or "text").lower()
                name = " ".join(filter(None, [item.get_attribute("name"), item.get_attribute("aria-label"), item.get_attribute("placeholder")])).lower()
                if kind in {"text", "tel", "number"} and ("code" in name or "代码" in name or not name):
                    candidates.append(item)
            except Exception:
                continue
        if len(candidates) >= len(code) and len(code) <= 8:
            for item, char in zip(candidates, code):
                item.fill(char)
            return
        if candidates:
            candidates[0].fill(code)
            return
        locator = self._visible_input(page, (
            "input[name*='code' i]", "input[id*='code' i]", "input[autocomplete='one-time-code']", "input[type='tel']", "input[type='text']"
        ))
        if locator is None:
            raise RuntimeError("未找到验证码输入框。")
        locator.fill(code)

    def _mail_code(self, task: RebindTask, *, new: bool, not_before: dt.datetime) -> str:
        # The Astrogate mailbox exposes IMAP (993/TLS) as its supported
        # programmatic interface.  Do not open or scrape its web UI: it can
        # show a stale message and creates a second login tab.  The legacy
        # pyyemail mailbox may still use its web session when available.
        webmail = None if new else self.old_webmail
        if webmail is not None:
            self.log(f"正在等待{webmail.label}网页中的新 Microsoft 验证码。")
            try:
                return webmail.wait_for_code(
                    timeout=self.options.otp_timeout_seconds,
                    poll=self.options.otp_poll_seconds,
                    stop_requested=self.stop_requested,
                )
            except Exception as exc:
                self.log(f"{webmail.label}网页取码失败，尝试 IMAP/手工输入：{exc}")
        if new:
            email_addr, password, host, port, label = (
                task.new_recovery_email, task.new_recovery_password, task.new_imap_host, task.new_imap_port, "新邮箱"
            )
        else:
            email_addr, password, host, port, label = (
                task.old_recovery_email, task.old_recovery_password, task.old_imap_host, task.old_imap_port, "旧邮箱"
            )
        if email_addr and password and host:
            self.log(f"正在从{label}读取 Microsoft 验证码：{email_addr}")
            return wait_for_code(
                host, port, email_addr, password,
                timeout=self.options.otp_timeout_seconds,
                poll=self.options.otp_poll_seconds,
                not_before=not_before,
                stop_requested=self.stop_requested,
            )
        return self.request_manual_code(f"请查看{label} {email_addr or '（页面所示邮箱）'}，输入刚收到的验证码：")

    @staticmethod
    def _is_email_confirmation_page(page) -> bool:
        try:
            body = page.locator("body").inner_text(timeout=5_000)
        except Exception:
            return False
        return bool(re.search(r"验证你的电子邮件|verify your email", body, re.I)
                    and re.search(r"发送验证码|send (?:a |the )?code", body, re.I))

    @staticmethod
    def _challenge_address(task: RebindTask, body: str) -> tuple[str, bool]:
        """Match the displayed, often masked, verification destination to this row."""
        candidates = re.findall(r"([\w.*•…-]+)@([\w.-]+\.[A-Za-z]{2,})", body.lower())
        masked = [(local, domain) for local, domain in candidates if any(mark in local for mark in ("*", "•", "…"))]
        shown = masked or candidates
        matches: list[tuple[str, bool]] = []
        for address, is_new in ((task.old_recovery_email, False), (task.new_recovery_email, True)):
            if not address or "@" not in address:
                continue
            local, domain = address.lower().split("@", 1)
            if any(domain == shown_domain and (
                shown_local.strip("*•…") in local or shown_local == local
            ) for shown_local, shown_domain in shown):
                matches.append((address, is_new))
        if len(matches) == 1:
            return matches[0]
        raise LoginNotConfirmed("无法唯一匹配页面提示的收码邮箱；未发送验证码，也未尝试换绑。")

    def _complete_identity_challenge(self, page, task: RebindTask) -> str:
        """Handle the common Microsoft existing-proof challenge when it appears."""
        self._check_stop()
        body = page.locator("body").inner_text(timeout=10_000)
        if re.search(r"次数已达到上限|次数.*上限|reached.*limit|too many (?:attempts|requests)", body, re.I):
            self.log("当前登录验证方式已达次数上限，切换到其他登录方法。")
            if not self._click_named(page, (r"其他登录方法", r"使用另一种方式登录", r"other (?:sign.?in|verification) method"), timeout=6_000):
                raise LoginNotConfirmed("当前验证方式已达上限，未找到其他登录方法；本行已停止。")
            page.wait_for_timeout(500)
            return "selected"
        if re.search(r"使用另一种方式登录|choose another way to sign in|other ways to sign in", body, re.I):
            # Prefer this row's newly added AS mailbox when both old and new
            # proofs are offered, as requested by the operator.
            address = task.new_recovery_email or task.old_recovery_email
            if not address:
                raise LoginNotConfirmed("登录方式列表中没有可匹配的邮箱；本行已停止。")
            local, domain = address.split("@", 1)
            pattern = rf"(?:将代码发送到|send.*code.*to).{{0,80}}{re.escape(local[:2])}[\w*•…]*@{re.escape(domain)}"
            if not self._click_named(page, (pattern,), timeout=6_000):
                raise LoginNotConfirmed(f"未找到与 {address} 对应的登录方式；本行已停止。")
            self._challenge_uses_new_email = bool(task.new_recovery_email and address == task.new_recovery_email)
            self.log(f"已选择从{'新' if self._challenge_uses_new_email else '旧'}邮箱接收登录验证码：{address}")
            page.wait_for_timeout(500)
            return "selected"
        challenge_words = ("verify your identity", "help us protect", "prove your identity", "验证你的身份", "帮助我们保护", "证明你的身份")
        code_field = self._visible_input(page, (
            "input[autocomplete='one-time-code']", "input[name*='otc' i]",
            "input[name*='code' i]", "input[aria-label*='代码']", "input[aria-label*='code' i]",
        ))
        email_confirmation = self._is_email_confirmation_page(page)
        challenge = email_confirmation or any(word.lower() in body.lower() for word in challenge_words)
        code_prompt = re.search(r"(enter|输入).{0,30}(code|代码)", body, re.I)
        if code_field is None and code_prompt and not email_confirmation:
            code_field = self._visible_input(page, ("input[type='tel']", "input[type='text']"))
        if not (challenge or code_prompt or code_field):
            return "none"

        requested = dt.datetime.now(dt.timezone.utc)
        if email_confirmation:
            address, self._challenge_uses_new_email = self._challenge_address(task, body)
            self.log(f"Microsoft 要求验证邮箱地址：{address}；随后从对应邮箱读取验证码。")
            confirm = self._visible_input(page, (
                "input[name*='ProofConfirmation' i]", "input[name*='email' i]",
                "input[type='email']", "input[type='text']",
            ))
            if confirm is None or (confirm.get_attribute("name") or "").lower() == "loginfmt":
                raise LoginNotConfirmed("验证邮箱页面未找到邮箱确认输入框；本行已停止。")
            confirm.fill(address)
            if not self._click_named(page, (r"发送验证码", r"send (?:a |the )?code"), timeout=5_000):
                raise LoginNotConfirmed("验证邮箱页面未找到发送验证码按钮；本行已停止。")
            page.wait_for_timeout(700)
            code_field = self._visible_input(page, (
                "input[autocomplete='one-time-code']", "input[name*='otc' i]",
                "input[name*='code' i]", "input[aria-label*='代码']", "input[aria-label*='code' i]",
            ))
        elif code_field is None:
            self.log("检测到现有安全验证，正在选择旧邮箱验证方式。")
            if task.old_recovery_email:
                prefix = re.escape(task.old_recovery_email.split("@", 1)[0][:3])
                self._click_named(page, (prefix, r"email.*code", r"通过电子邮件.*代码", r"发送.*代码"), timeout=5_000)
            else:
                self._click_named(page, (r"email.*code", r"通过电子邮件.*代码", r"发送.*代码"), timeout=5_000)
            page.wait_for_timeout(600)
            # Never confuse the Microsoft username box with a proof-confirmation box.
            confirm = self._visible_input(page, ("input[name*='ProofConfirmation' i]",))
            if confirm is not None and task.old_recovery_email and not confirm.input_value():
                confirm.fill(task.old_recovery_email)
                self._click_named(page, (r"send code", r"发送代码", r"next", r"下一步"), timeout=5_000)
                page.wait_for_timeout(600)
            code_field = self._visible_input(page, (
                "input[autocomplete='one-time-code']", "input[name*='otc' i]",
                "input[name*='code' i]", "input[aria-label*='代码']", "input[aria-label*='code' i]",
            ))

        if code_field is not None:
            if self._challenge_uses_new_email is None:
                _, self._challenge_uses_new_email = self._challenge_address(task, body)
            label = "新邮箱" if self._challenge_uses_new_email else "旧邮箱"
            self.log(f"已进入{label}验证码页；保持当前页面，不重新导航。")
            code = self._mail_code(task, new=self._challenge_uses_new_email, not_before=requested - dt.timedelta(seconds=5))
            self._fill_code(page, code)
            if not self._click_named(page, (r"verify", r"验证", r"next", r"下一步", r"sign in", r"登录")):
                page.keyboard.press("Enter")
            page.wait_for_timeout(800)
            return "submitted"
        return "selected"

    @staticmethod
    def _is_security_page(page) -> bool:
        location = urlsplit(page.url)
        if location.scheme != "https":
            return False
        path = unquote(location.path).strip("/").lower()
        # Microsoft currently serves the same security-info experience from
        # two URLs.  Some accounts stay on the legacy proof-management route,
        # while others are redirected to the newer account.microsoft.com UI.
        # Treat both as authoritative security pages; otherwise a successful
        # login can sit on the visible security page until _login times out.
        if location.hostname == "account.live.com":
            return path == "proofs/manage/additional"
        if location.hostname == "account.microsoft.com":
            return path == "security" or path.startswith("security/")
        return False

    def _wait_security_content(self, page, timeout_seconds: int = 45) -> str:
        """Wait for the security app to hydrate after its URL has changed."""
        deadline = time.monotonic() + timeout_seconds
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            self._check_stop()
            if not self._is_security_page(page):
                raise RuntimeError("Microsoft 页面离开了安全信息页，不能继续换绑。")
            try:
                body = page.locator("body").inner_text(timeout=2_000)
                if re.search(r"证明你的身份的方法|管理.*登录.*验证|添加另一种登录|ways to (?:sign in|prove)|add (?:a|another) way", body, re.I):
                    return body
            except Exception as exc:
                last_error = exc
            page.wait_for_timeout(400)
        detail = f"（最后错误：{type(last_error).__name__}）" if last_error else ""
        raise RuntimeError(f"Microsoft 安全信息页加载超时{detail}；本行未执行换绑。")

    def _login(self, page, task: RebindTask) -> None:
        self.log(f"登录 Microsoft 账号：{task.account_email}")
        page.goto(MANAGE_PROOFS_URL, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(700)
        if self._is_security_page(page):
            return
        username = None if self._is_email_confirmation_page(page) else self._visible_input(
            page, ("input[name='loginfmt']", "input[name*='login' i]", "input[type='email']")
        )
        if username is not None:
            username.fill(task.account_email)
            if not self._click_named(page, (r"next", r"下一步")):
                self._press_enter(page)
            page.wait_for_timeout(900)
        password = None if self._is_email_confirmation_page(page) else self._visible_input(
            page, ("input[name='passwd']", "input[type='password']")
        )
        if password is not None:
            password.fill(task.current_password)
            if not self._click_named(page, (r"sign in", r"登录", r"下一步")):
                self._press_enter(page)
            page.wait_for_timeout(900)

        # The Microsoft login and proof pages redirect asynchronously. Do not
        # call goto() while a code form is visible: that discards its challenge.
        # Microsoft may take several seconds to finish the post-code redirect
        # (especially when the account is served by the newer security UI).
        # Keep the challenge page intact, but allow a longer confirmation
        # window and perform one safe navigation only after the code form has
        # disappeared.
        deadline = time.monotonic() + 90
        security_navigation_attempted = False
        challenge_selected = False
        code_submitted = False
        while time.monotonic() < deadline:
            self._check_stop()
            if self._is_security_page(page):
                return
            body = page.locator("body").inner_text(timeout=10_000)
            if re.search(r"有关\s*Microsoft\s*帐户的快速说明|quick (?:note|overview) about (?:your )?Microsoft account", body, re.I):
                if self._click_named(page, (r"^确定$", r"^OK$", r"^continue$", r"^继续$"), timeout=1_500):
                    self.log("完成 Microsoft 登录后的账户说明确认页。")
                # The notice disappears asynchronously; a stale body snapshot
                # can outlive its button while the stay-signed-in page loads.
                page.wait_for_timeout(900)
                continue
            location = urlsplit(page.url)
            if location.hostname in {"login.live.com", "login.microsoftonline.com"}:
                if re.search(r"(stay signed in|保持登录)", body, re.I):
                    self._click_named(page, (r"^no$", r"^否$"), timeout=2_000)
                elif not code_submitted:
                    code_field = self._visible_input(page, (
                        "input[autocomplete='one-time-code']", "input[name*='otc' i]",
                        "input[name*='code' i]", "input[aria-label*='代码']", "input[aria-label*='code' i]",
                    ))
                    if (code_field is not None or not challenge_selected
                            or self._is_email_confirmation_page(page)
                            or re.search(r"(enter|输入).{0,30}(code|代码)|次数.*上限|使用另一种方式登录", body, re.I)):
                        stage = self._complete_identity_challenge(page, task)
                        challenge_selected = stage in {"selected", "submitted"}
                        code_submitted = stage == "submitted"
                if code_submitted:
                    # A successful code submit can briefly remain on a
                    # login.live.com URL without a code input while the
                    # redirect is queued. Navigate to the authoritative page
                    # once in that specific state; never do this while a
                    # challenge/code form is still visible.
                    code_input = self._visible_input(page, (
                        "input[autocomplete='one-time-code']", "input[name*='otc' i]",
                        "input[name*='code' i]", "input[type='tel']",
                    ))
                    if code_input is None and not re.search(
                        r"验证你的电子邮件|verify your email|输入.{0,30}(代码|code)|使用另一种方式登录|other ways to sign in",
                        body, re.I,
                    ) and not security_navigation_attempted:
                        security_navigation_attempted = True
                        page.goto(MANAGE_PROOFS_URL, wait_until="domcontentloaded", timeout=60_000)
                if code_submitted and self._visible_input(page, ("input[type='email']", "input[name='loginfmt']")) is not None:
                    raise LoginNotConfirmed("验证码步骤后返回账号输入页，登录会话未建立；本行已停止，未执行换绑。")
            elif location.hostname in {"account.live.com", "account.microsoft.com"} and not security_navigation_attempted:
                # Only navigate after Microsoft has finished login and left
                # login.live.com; never interrupt a challenge in progress.
                if not re.search(
                    r"验证你的电子邮件|verify your email|输入.{0,30}(代码|code)|使用另一种方式登录|other ways to sign in",
                    body, re.I,
                ):
                    security_navigation_attempted = True
                    page.goto(MANAGE_PROOFS_URL, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(500)
        observed = urlsplit(page.url)
        observed_host = observed.hostname or "unknown-host"
        observed_path = unquote(observed.path).strip("/") or "/"
        raise LoginNotConfirmed(
            f"登录或验证码提交后未进入安全信息页（当前页面 {observed_host}/{observed_path}）；"
            "本行未执行换绑。"
        )

    def _add_new_proof(self, page, task: RebindTask) -> None:
        self._check_stop()
        if not self._is_security_page(page):
            raise RuntimeError("尚未进入 Microsoft 安全信息页，不能添加验证邮箱。")
        self.log(f"添加新验证邮箱：{task.new_recovery_email}")
        current_body = self._wait_security_content(page).lower()
        if task.new_recovery_email.lower() in current_body:
            self.log("新验证邮箱已存在，跳过重复添加。")
            return
        requested = dt.datetime.now(dt.timezone.utc)
        clicked = self._click_named(page, (
            r"add.*(way|method|sign in|verify)", r"添加.*(登录|验证|方式)", r"添加新的登录", r"添加另一种"
        ), timeout=12_000)
        if not clicked:
            try:
                clicked = bool(page.evaluate("""() => {
                  const nodes = [...document.querySelectorAll('a,button,[role="button"],[role="link"]')];
                  const node = nodes.find(e => /添加另一种登录|添加.*登录.*方式|add.*(sign.?in|verify|method|way)/i.test((e.innerText || e.textContent || '').trim()));
                  if (!node) return false; node.click(); return true;
                }"""))
            except Exception:
                clicked = False
        if not clicked:
            raise RuntimeError("未找到“添加登录/验证方式”按钮。页面结构可能已更新。")
        page.wait_for_timeout(500)
        if not self._click_named(page, (r"email.*code", r"电子邮件.*代码", r"通过电子邮件"), timeout=8_000):
            raise RuntimeError("未找到“通过电子邮件发送代码”选项。")
        page.wait_for_timeout(500)
        email_input = self._new_proof_email_input(page)
        email_input.fill(task.new_recovery_email)
        if not self._click_named(page, (r"next", r"下一步", r"send", r"发送")):
            self._press_enter(page)
        page.wait_for_timeout(800)
        code = self._mail_code(task, new=True, not_before=requested)
        self._fill_code(page, code)
        if not self._click_named(page, (r"next", r"下一步", r"verify", r"验证", r"finish", r"完成")):
            page.keyboard.press("Enter")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not self._is_security_page(page):
            page.wait_for_timeout(500)
        if not self._is_security_page(page):
            raise RuntimeError("提交新邮箱验证码后未返回安全信息页；未执行旧邮箱删除。")
        body = self._wait_security_content(page).lower()
        if task.new_recovery_email.lower() not in body:
            raise RuntimeError("新验证邮箱提交后未在安全信息页面确认到，未执行删除旧绑定。")
        self.log("已在安全信息页面确认新验证邮箱。")

    def _remove_old_proof(self, page, task: RebindTask) -> bool:
        if not task.remove_old:
            return False
        self._check_stop()
        if not self._is_security_page(page):
            raise RuntimeError("不在 Microsoft 安全信息页；未执行旧邮箱删除。")
        self._wait_security_content(page)
        rows = page.locator("[id^='Email']")
        found: list[tuple[str, object]] = []
        for index in range(rows.count()):
            row = rows.nth(index)
            addresses = set(re.findall(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", row.inner_text(), re.I))
            if len(addresses) != 1:
                raise RuntimeError("安全信息行的邮箱地址不唯一，拒绝删除。")
            found.append((next(iter(addresses)).lower(), row))
        new_address = task.new_recovery_email.lower()
        if new_address not in [address for address, _ in found]:
            raise RuntimeError("安全信息列表未显示新邮箱；未执行旧邮箱删除。")
        if len(found) == 1:
            self.log("安全信息列表只剩新邮箱，无需删除其他邮箱。")
            return False
        if len(found) != 2:
            raise RuntimeError(f"安全信息列表有 {len(found)} 个邮箱，不符合双邮箱换绑情况；未删除任何邮箱。")
        old_address, row = next((address, row) for address, row in found if address != new_address)
        self.log(f"安全信息页有两个邮箱；保留 {new_address}，移除原绑定 {old_address}。")
        delete_button = row.get_by_role("button", name=re.compile(r"^(删除|移除|delete|remove)$", re.I))
        if not delete_button.count():
            row.get_by_role("button").first.click(timeout=8_000)
            page.wait_for_timeout(350)
            delete_button = row.get_by_role("button", name=re.compile(r"^(删除|移除|delete|remove)$", re.I))
        if delete_button.count() != 1:
            raise RuntimeError("旧邮箱行展开后未找到唯一删除按钮；已保留旧绑定。")
        delete_button.click(timeout=8_000)
        dialog = page.get_by_role("dialog")
        dialog.last.wait_for(timeout=8_000)
        prompt = dialog.last.inner_text(timeout=5_000).lower()
        if old_address not in prompt or new_address in prompt:
            raise RuntimeError("删除确认框邮箱地址不匹配，未提交删除。")
        confirm = dialog.last.get_by_role("button", name=re.compile(r"^(删除|移除|delete|remove)$", re.I))
        if confirm.count() != 1:
            raise RuntimeError("删除确认框没有唯一的删除按钮，未提交删除。")
        # The modern account.microsoft.com dialog occasionally keeps the
        # first click in the overlay while its command surface is still
        # attaching.  Click once normally, then verify the dialog state before
        # considering the request submitted; a single retry is safe because
        # the confirmation dialog is still explicitly present.
        confirm.click(timeout=8_000)

        # Microsoft displays an explicit success modal before updating the
        # security-info list. Dismiss it, then verify the authoritative rows.
        deadline = time.monotonic() + 20
        success_seen = False
        retried_confirmation = False
        while time.monotonic() < deadline:
            if not self._is_security_page(page):
                raise RuntimeError("删除旧邮箱后离开了安全信息页，无法确认是否移除。")
            dialogs = page.get_by_role("dialog")
            if dialogs.count():
                current_dialog = dialogs.last
                text = current_dialog.inner_text(timeout=5_000).lower()
                if re.search(r"电子邮件已删除|email (?:has been )?deleted", text, re.I):
                    success_seen = True
                    if old_address not in text:
                        raise RuntimeError("删除成功提示未指明旧邮箱，无法确认。")
                    ok = current_dialog.get_by_role("button", name=re.compile(r"^(确定|ok)$", re.I))
                    if ok.count() == 1:
                        ok.click(timeout=5_000)
                    page.wait_for_timeout(400)
                elif (old_address in text and re.search(r"删除电子邮件|delete.*email", text, re.I)
                      and not retried_confirmation):
                    # If the first click was swallowed by the animated
                    # overlay, submit the still-visible confirmation once via
                    # the current dialog rather than the stale locator.
                    retried_confirmation = True
                    retry = current_dialog.get_by_role("button", name=re.compile(r"^(删除|移除|delete|remove)$", re.I))
                    if retry.count() == 1:
                        retry.click(timeout=5_000, force=True)
                    else:
                        self._press_enter(page)
                    page.wait_for_timeout(500)
            current_rows = page.locator("[id^='Email']")
            row_text = self._security_list_text(page, current_rows)
            if old_address not in row_text and new_address in row_text:
                self.log("已在安全信息页确认旧邮箱移除、新邮箱仍在。")
                return True
            page.wait_for_timeout(500)

        # The list is client-rendered and can retain the deleted row after the
        # success response.  Reload the same security page once, then verify
        # against the freshly rendered list (not the transport response).
        try:
            page.reload(wait_until="domcontentloaded", timeout=60_000)
            self._wait_security_content(page)
            current_rows = page.locator("[id^='Email']")
            row_text = self._security_list_text(page, current_rows)
            if old_address not in row_text and new_address in row_text:
                self.log("刷新安全信息页后确认旧邮箱移除、新邮箱仍在。")
                return True
        except Exception as exc:
            self.log(f"删除后刷新安全信息页失败：{type(exc).__name__}: {exc}")
        raise RuntimeError("删除后未确认旧邮箱从安全信息列表消失。" + ("已见删除成功提示。" if success_seen else ""))

    @staticmethod
    def _security_list_text(page, rows) -> str:
        """Return rendered security-method text while excluding modal text.

        Microsoft has shipped both ``#Email*`` rows and a newer component tree.
        Prefer the explicit rows; when that tree is absent, use the visible
        security page body with dialog text removed so a delete-confirmation
        prompt cannot be mistaken for an active method.
        """
        parts: list[str] = []
        try:
            for index in range(rows.count()):
                row = rows.nth(index)
                if row.is_visible():
                    parts.append(row.inner_text(timeout=2_000))
        except Exception:
            parts = []
        if parts:
            return "\n".join(parts).lower()
        try:
            body = page.locator("body").inner_text(timeout=5_000)
            dialogs = page.get_by_role("dialog")
            for index in range(dialogs.count()):
                try:
                    body = body.replace(dialogs.nth(index).inner_text(timeout=2_000), "")
                except Exception:
                    continue
            return body.lower()
        except Exception:
            return ""

    def _change_password(self, page, task: RebindTask) -> None:
        if not task.change_password or not task.new_account_password:
            return
        self._check_stop()
        self.log("正在修改 Microsoft 账号密码。")
        page.goto(CHANGE_PASSWORD_URL, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(700)
        passwords = page.locator("input[type='password']:visible")
        if passwords.count() < 2:
            raise RuntimeError("修改密码页面输入框数量异常。")
        if passwords.count() >= 3:
            passwords.nth(0).fill(task.current_password)
            passwords.nth(1).fill(task.new_account_password)
            passwords.nth(2).fill(task.new_account_password)
        else:
            passwords.nth(0).fill(task.new_account_password)
            passwords.nth(1).fill(task.new_account_password)
        if not self._click_named(page, (r"save", r"保存", r"submit", r"提交")):
            self._press_enter(page)
        page.wait_for_timeout(1000)

    def _acquire_proxy(self) -> VerifiedProxy:
        if not self.options.proxy_api_url.strip():
            raise ProxyUnavailable("未配置每行换 IP 接口；本行未换绑，也不会直连。")
        try:
            verified = acquire_verified_proxy(
                self.options.proxy_api_url,
                attempts=self.options.proxy_attempts,
                log=self.log,
                exclude_ips={self._previous_proxy_ip} if self._previous_proxy_ip else set(),
                retry_interval_seconds=self.options.proxy_poll_seconds,
                stop_requested=self.stop_requested,
            )
        except ProxyCheckStopped as exc:
            raise Stopped(str(exc)) from exc
        self._previous_proxy_ip = verified.exit_ip
        self.on_proxy_verified(verified.exit_ip)
        return verified

    def run_one(self, browser, task: RebindTask, *, verified_proxy: VerifiedProxy | None = None) -> TaskResult:
        started = self._now()
        screenshot = ""
        context = None
        old_webmail_context = None
        status = "failed"
        message = ""
        new_confirmed = False
        old_removed = False
        password_changed = False
        try:
            self._check_stop()
            context_args = {"locale": "zh-CN", "viewport": {"width": 1360, "height": 900}}
            if self.options.use_proxy:
                verified = verified_proxy or self._acquire_proxy()
                context_args["proxy"] = verified.playwright()
            context = browser.new_context(**context_args)
            self.old_webmail = None
            self.new_webmail = None
            self._challenge_uses_new_email = None
            if self.options.open_webmail_tabs:
                if task.old_recovery_email and task.old_recovery_password:
                    try:
                        old_context = context
                        if self.options.old_webmail_proxy_url.strip():
                            old_webmail_context = browser.new_context(
                                locale="zh-CN", viewport={"width": 1360, "height": 900},
                                proxy=_parse_candidate(self.options.old_webmail_proxy_url).playwright(),
                            )
                            old_context = old_webmail_context
                            self.log("旧邮箱使用独立的本机代理连接，不复用账号的动态代理。")
                        self.old_webmail = open_webmail(
                            old_context, url=self.options.old_webmail_url,
                            address=task.old_recovery_email, password=task.old_recovery_password,
                            label="旧邮箱", log=self.log,
                        )
                    except Exception as exc:
                        self.log(f"旧邮箱网页登录失败，将在需要时手工取码：{type(exc).__name__}: {exc}")
                # Astrogate's documented integration is IMAP over TLS, not
                # the Roundcube web page.  Leave the browser context focused
                # on the Microsoft flow and let _mail_code poll IMAP.
                if task.new_recovery_email and task.new_recovery_password:
                    self.log("新邮箱使用 Astrogate IMAP 接口收取验证码（993/TLS），不打开网页邮箱。")
            page = context.new_page()
            page.set_default_timeout(self.options.action_timeout_ms)
            self._login(page, task)
            location = urlsplit(page.url)
            if (location.scheme != "https" or location.hostname != "account.live.com"
                    or unquote(location.path).strip("/").lower() != "proofs/manage/additional"):
                raise LoginNotConfirmed("未确认进入安全信息页。本行未执行换绑，队列已停止。")
            self._add_new_proof(page, task)
            new_confirmed = True
            self.on_new_proof_confirmed(task)
            old_removed = self._remove_old_proof(page, task)
            self._change_password(page, task)
            password_changed = bool(task.change_password and task.new_account_password)
            status = "success"
            message = "新验证邮箱已确认" + ("，旧邮箱已移除" if old_removed else "") + ("，账号密码已修改" if password_changed else "")
        except LoginNotConfirmed as exc:
            status, message = "login_unconfirmed", str(exc)
        except ProxyUnavailable as exc:
            status, message = "proxy_unavailable", str(exc)
        except Stopped as exc:
            status = "partial" if new_confirmed else "stopped"
            message = ("新验证邮箱已确认，但任务已停止；旧安全邮箱保持不变。" if new_confirmed else str(exc))
        except Exception as exc:
            status = "partial" if new_confirmed else "failed"
            prefix = "新验证邮箱已确认，但后续步骤失败；" if new_confirmed else ""
            message = prefix + f"{type(exc).__name__}: {exc}"
            self.log(message)
        finally:
            if context is not None:
                try:
                    self.options.screenshot_dir.mkdir(parents=True, exist_ok=True)
                    path = self.options.screenshot_dir / f"row-{task.row_number}-{self._safe_name(task.account_email)}-{status}.png"
                    pages = context.pages
                    if pages:
                        pages[-1].screenshot(path=str(path), full_page=True)
                        screenshot = str(path.resolve())
                except Exception as exc:
                    self.log(f"截图失败：{exc}")
                if not (status == "failed" and self.options.keep_browser_on_failure):
                    try:
                        context.close()
                    except Exception:
                        pass
                    if old_webmail_context is not None:
                        try:
                            old_webmail_context.close()
                        except Exception:
                            pass
        return TaskResult(
            row_number=task.row_number,
            account_email=task.account_email,
            new_recovery_email=task.new_recovery_email,
            status=status,
            message=message,
            started_at=started,
            finished_at=self._now(),
            screenshot=screenshot,
        )

    def run_all(self, tasks: list[RebindTask], on_result: Callable[[TaskResult], None] | None = None) -> list[TaskResult]:
        from playwright.sync_api import sync_playwright

        results: list[TaskResult] = []
        self.options.screenshot_dir = Path(self.options.screenshot_dir)
        with sync_playwright() as playwright:
            browser = None
            try:
                for index, task in enumerate(tasks, start=1):
                    if self.stop_requested():
                        break
                    self.on_task_start(task, index, len(tasks))
                    verified = None
                    result = None
                    if self.options.use_proxy:
                        self.log(f"[{index}/{len(tasks)}] 登录前检测代理：{task.account_email}")
                        try:
                            verified = self._acquire_proxy()
                        except (ProxyUnavailable, Stopped) as exc:
                            now = self._now()
                            result = TaskResult(
                                row_number=task.row_number,
                                account_email=task.account_email,
                                new_recovery_email=task.new_recovery_email,
                                status="stopped" if isinstance(exc, Stopped) else "proxy_unavailable",
                                message=str(exc), started_at=now, finished_at=now,
                            )
                    if result is None:
                        if browser is None:
                            launch_args = {"headless": self.options.headless,
                                           "slow_mo": self.options.slow_mo_ms}
                            if not self.options.use_proxy and self.options.disable_system_proxy:
                                launch_args["args"] = ["--no-proxy-server"]
                            browser = playwright.chromium.launch(**launch_args)
                        mode = "代理已验证" if self.options.use_proxy else "代理已关闭，使用直连"
                        self.log(f"[{index}/{len(tasks)}] {mode}，开始处理 {task.account_email}")
                        result = self.run_one(browser, task, verified_proxy=verified)
                    results.append(result)
                    if on_result:
                        on_result(result)
                    self.log(f"[{index}/{len(tasks)}] {result.status}: {result.message}")
                    # A per-account failure should not prevent the configured
                    # batch from advancing. Only an explicit stop (or the
                    # shared stop flag) terminates the queue.
                    if result.status == "stopped" or self.stop_requested():
                        break
            finally:
                if browser is not None:
                    browser.close()
        return results
