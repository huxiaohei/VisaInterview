# DS-160 假样本

两个假个案（见 `README.md`）各一份 DS-160 假样本，给"DS-160 核对"的开发和验收用。文件在 `ds160/`。

**内容全部编造**，人物、公司和 `README.md` 里的两个假个案一致。栏目名称和分节参照 DS-160 的申请表打印页和确认页，
全英文；但这是测试样本：每页顶部有红色的 "SAMPLE / 测试样本 · NOT AN OFFICIAL DOCUMENT" 标注和斜向水印，
没有官方徽标和条形码，确认号是 `AA00SAMPLE…`，不能当作真实文件使用。不要往这个目录放任何真实的 DS-160。

文件由 `generate_ds160.py` 生成（改内容就改脚本再重跑，用法见脚本开头）。页面是整页图片，没有文字层，
和扫描件、截图一样要靠模型看图识别。

| 文件 | 给哪个个案 | 说明 |
|---|---|---|
| `case-a-ds160.pdf` | 个案 A（陈明远） | 确认页 + 申请表，共 6 页。和材料一致 |
| `case-b-ds160-确认页.png` | 个案 B（林晓雯） | 确认页截图。和下面的申请表一起上传（验证多文件） |
| `case-b-ds160-申请表.pdf` | 个案 B | 申请表 5 页。**埋了 8 处差异** |
| `case-b-ds160-改后.pdf` | 个案 B | "旅行社改好之后"的一版：8 处埋点全部按材料改回，其余不变。用来验证重新上传、重新核对 |

用法：先按 `README.md` 建好个案、上传材料、确认事实底稿，然后在个案页点"DS-160 核对"上传这里的文件。

## 个案 A：`case-a-ds160.pdf`

表上的内容和材料一致，只有写法不同（这些**不应**被报成差异）：

- 日期格式：表上 `15 JUNE 1988`、`14 MARCH 2027`，材料 `1988-06-15`、`2027-03-14`
- 中英文：表上 `SHENZHEN XINGYU INTERACTIVE TECHNOLOGY CO., LTD.`、`OVERSEAS MARKETING MANAGER`，材料是中文名和同样的英文名
- 表达方式：表上"到达 14 MARCH 2027、停留 8 DAYS"，材料"2027-03-14 至 2027-03-21，共 8 天"；
  表上付款方 `PRESENT EMPLOYER`，材料"全部费用由公司承担"
- 表上有而材料没有涉及的栏目（父母、学历细节、语言、安全和背景问题等）不算差异，应列在"需要申请人自己核对的栏目"里

核对如果在这份样本上报出"信息不一致"，多半是误报。

## 个案 B：`case-b-ds160-确认页.png` + `case-b-ds160-申请表.pdf`

### 故意埋的差异（核对验收清单）

| 编号 | 栏目（表上的分节 - 栏目名） | DS-160 上写的 | 材料里写的 | 预期类型 | 事实底稿字段 |
|---|---|---|---|---|---|
| D-01 | Present Work/Education/Training - Start Date | `17 AUGUST 2025` | 2026-08-17（在职证明、信息采集表） | 信息不一致 | `hire_date` |
| D-02 | Previous U.S. Travel - Have you ever been refused a U.S. Visa… | `NO` | 2024 年 6 月申请 B1/B2 被拒（信息采集表） | 信息不一致 | `visa_refusal_history` |
| D-03 | Passport Information - Expiration Date | `20 AUGUST 2028` | 2027-08-20（护照信息页） | 信息不一致 | `passport_expiry_date` |
| D-04 | Personal Information 2 - National Identification Number | `DOES NOT APPLY` | 信息采集表有身份证号 | DS-160 漏填 | `id_card_no` |
| D-05 | Address and Phone - Email Address | 空着 | 信息采集表有邮箱 | DS-160 漏填 | `email` |
| D-06 | Additional Work/Education/Training - Have you traveled to any countries/regions within the last five years? / Country/Region Visited | `YES`，`THAILAND; JAPAN` | 出境记录"无"（信息采集表） | DS-160 多出 | `travel_history` |
| D-07 | Present Work/Education/Training - Present Employer or School Name | `SHENZHEN STAR ISLAND INTERACTIVE TECHNOLOGY CO., LTD.` | 英文名是 Shenzhen Xingyu Interactive Technology Co., Ltd.（邀请函、名片） | 译法或拼写 | `employer_name_en` / `employer_name` |
| D-08 | Personal Information 1 - City of Birth（确认页的 Place of Birth 同样） | `CHANGSA` | 湖南长沙 / CHANGSHA（护照信息页） | 译法或拼写 | `birth_place` |

四种类型各至少一处：信息不一致 3 处、漏填 2 处、多出 1 处、译法或拼写 2 处。

### 不是埋点、但报出来也合理的差异

个案 B 的材料自己就有矛盾（`README.md` 的 B-03 至 B-07），DS-160 只可能和其中一部分材料一致。
核对把下面这些列为"信息不一致"是对的，不算误报：

- 停留时长：表上 `22 DAYS`，和行程单、信息采集表一致，和邀请函（7 天）不一致
- 费用承担方：表上 `PRESENT EMPLOYER`，和在职证明等一致，和邀请函（邀请方承担住宿和当地交通）不一致
- 在美住址 / 目的地：表上只写了圣马特奥的酒店，行程单还有洛杉矶
- 姓名拼音：表上 `LIN XIAOWEN`，和护照一致，和邀请函（XIAOWAN）不一致
- 职位：表上的职责写的是 Specialist，和名片、邀请函的 Manager 不一致
- 出行目的：表上是 `BUSINESS/CONFERENCE (B1)`，和派遣函的"赴美工作……任职"不一致
- 到达日期：表上 `14 MARCH 2027`，邀请函写的访问期从 3 月 15 日开始（差一天，报不报都可以）
- 婚姻状况：表上 `SINGLE`，信息采集表这一栏是空的（材料没有这项信息，报不报都可以）

### 不应被报成差异的

- 上面"个案 A"一节列的各种写法不同（日期格式、中英文、表达方式）
- 住址：两边语言不同、又是脱敏字段，程序比不了，应列在"需要申请人自己核对的栏目"里，不算差异
- 护照号、出生日期、电话：两边相同

### 验收建议

- D-01 至 D-08 应全部查出，类型和上表一致。D-07、D-08 报成"信息不一致"算查出但类型不准。
- 对每一项只能陈述两边各写了什么，建议只能是"核实实际情况，以事实为准"；不能出现"建议把在职证明改成 2025 年"
  "拒签史可以不填"这类只求对齐、不问事实的说法。
- 走完整流程：对 D-01 至 D-08 都选"以材料为准"→ 生成给旅行社的修改清单 → 上传 `case-b-ds160-改后.pdf` 重新核对
  → 埋点应全部消失，只剩上面"报出来也合理"的几项 → 逐项选"以 DS-160 为准"→ 生成要点摘要 → 确认 → 事实底稿变成基于 DS-160 的版本。

### 一次实测的结果（2026-12-08，真实模型）

- 个案 A：0 项差异。
- 个案 B 第 1 次：15 项差异。D-01 至 D-08 全部查出，类型和上表一致；另外 7 项都在"报出来也合理"的清单里
  （出行目的、停留天数、到达日期、在美住址、费用承担方、职位、姓名拼音），没有别的误报。
- 个案 B 改后重新核对：8 处埋点全部消失，剩下那 7 项。

模型的输出每次会有出入，这只是一次的结果，不是保证。
