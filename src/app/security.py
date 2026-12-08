"""密码哈希统一门面——全项目只有这一个 PasswordHash 实例。

规则：
- PasswordHash.recommended() 当前返回 argon2id（OWASP 推荐，内存难解）。
- 哈希串自带参数（版本/内存/迭代），将来调参升级后旧哈希仍可校验。
- 明文密码只允许在"收到请求 → 算出哈希"的数百毫秒内存活，禁止落日志。
"""

from __future__ import annotations

from pwdlib import PasswordHash

password_hasher = PasswordHash.recommended()
