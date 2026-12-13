# 开发验证台

`identity-demo.html` 是应用内身份预览/剖切/变更面板的浏览器验证页（不进入生产构建）。

```bash
npm run dev
# http://127.0.0.1:5173/dev/identity-demo.html
```

静态资产在 `public/dev/identity-demo/`（由真机 `sw_identity` 导出）。
自动化脚本见 `tests/ui_identity_preview_live.py`。
