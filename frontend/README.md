# 前端设计 tokens（方案 A）

**可执行的 Vue 应用程式在上一层目录 `../web/`**（请见 `web/README.md`）。

本目录保留 **`styles/direction-a-tokens.css`** 作为单一来源时，请与 `web/src/assets/direction-a-tokens.css` 同步维护。

## Tailwind（v4 范例）

在 CSS 中 `@import "./styles/direction-a-tokens.css";` 后以 `@theme { --color-accent: var(--color-accent); }` 对应语意色，或于 `tailwind.config` 的 `theme.extend.colors` 指向同一变数。
