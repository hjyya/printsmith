## 解决什么 / What does this fix

<!-- 一句话说明用户可感知的变化 / One line describing the user-visible change -->

## 如何验证 / How was it verified

- [ ] `python tests/test_analyze.py`
- [ ] `python tests/test_batch.py`
- [ ] `python tests/test_e2e.py`
- [ ] （涉及参数决策）附一次真实切片结果：耗材 / 时间 / `config_mismatches`

## 影响范围 / Impact

- [ ] 不改变输出 3MF 的参数 / No change to generated 3MF settings
- [ ] 改变参数决策（请在下方列出键与理由）/ Changes parameter decisions (list keys and reasons)

## 检查清单 / Checklist

- [ ] 提交信息符合约定式提交（feat/fix/docs/chore/refactor/test）
- [ ] 没有硬编码本机路径或凭据 / No local paths or credentials
- [ ] 非法参数仍然报错，没有被静默忽略 / Invalid settings still fail loudly
- [ ] 中英文文档同步更新（如涉及 UI/README）/ Bilingual docs updated if needed
