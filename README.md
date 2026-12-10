# experimental-typography-skill V4.1

基于 [image-play-skill](https://github.com/1NWZ/image-play-skill) 的看图、配色与原图合成思路，为每张照片设计独立的实验文字布局。每张使用 2–4 组字，最多一枚粗体大字。Python 负责字形和原片合成，视觉模型负责每张图的判断和排版。

## 安装与运行

把解压后的 `experimental-typography-skill/` 目录放进所用宿主的技能目录即可调用。也可以直接运行脚本。以下命令在技能目录下执行。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python scripts/render.py bind photo-a.jpg photo-b.jpg -o sources.json
python scripts/render.py render sources.json layout.json -o rendered
```

需要 Python 3.10+。`bind` 的参数顺序就是交付顺序。用 [模型调用说明](references/model-calls.md) 生成 `layout.json`，其中每图的顺序、ID 和 SHA-256 都与清单对应；源图原路径可包含空格，命令中请给它加引号。了解完整字段可读 [JSON Schema](references/layout.schema.json)。

程序输出同尺寸 PNG，名称为 `001.png`、`002.png` 等。成功行包含原图哈希、尺寸、字组边界和按透明度加权的文字面积。V4.1 还报告每组的实际字体、形变后占幅，以及提供 `guide` 时字边与参照线的夹角。V4.0 的布局可在 V4.1 中使用，包含 `guide` 的布局配合 V4.1 或更新渲染器运行。

布局通过结构校验后，单图错误写入标准错误，其余图继续渲染，进程返回非零。修订后可加 `--only 002` 并换一个输出目录。已有同名文件受到保护，请在支持硬链接的本地工作目录中运行。

## 字体与原片

macOS 优先使用系统 Hiragino Sans GB W6 与 Heiti SC Light。脚本也会尝试常见的 Linux Noto CJK 和 Windows 微软雅黑路径。可用 `--bold-font`、`--thin-font` 指定支持当前汉字的真实粗细字库。TTC 面用 `--bold-index`、`--thin-index` 选择，默认 0。可变字重字体用 `--bold-axis 800`、`--thin-axis 200` 选择字重。

对照参考时，`font_face` 给出实际字体的家族和样式，采用可变字重时用 `font_weight_axis` 查看指定的轴值。`span_fraction` 按宽和高分别表示该组墨迹外框占整图的比例。参考 [「风」「冰」字面实测](references/typography-rules.md) 检查宽窄、收束和可读性。换字库可能改变笔画与墨迹边界。

输入为 Pillow 能读取的静态照片，常见格式为 JPEG、PNG、WebP 和 TIFF。源尺寸以 EXIF 方向校正后的宽高为准。标准 RGB(A) 输入的文字区外像素保持原值，保留可用的 RGB ICC 色彩配置。带配置的 CMYK 或灰度照片可转为 sRGB，其它特殊色彩模式可先用本地工具转为同尺寸的带配置 RGB(A) PNG 后绑定。导出 PNG 保留方向处理结果，独立于原图的 EXIF 信息。

## 案例与测试

五图版式见 [审核布局](examples/review-layout.json) 和 [案例说明](references/examples.md)。复跑时在同一条 `bind` 命令中依次列出该批四张原片与蓝桌咖啡原片，再将生成的清单和审核布局传给渲染器。单独将瓜果原片绑为 001 即可跑 [瓜果重排布局](examples/melon-layout.json)。样片的粗、细档为本机汉仪雅酷黑 95W 和 45W，可在本机选择相同字体或用现有的粗细黑体重跑。

```bash
python -m unittest discover -s tests -v
```

测试自建临时图像，检查两份 schema、四点单应矩阵、局部网格形变、粗字和细字合成、EXIF 与 ICC、保护区、批量失配和保留现有输出。需安装可渲染测试汉字的默认字体，也可通过 `ET_BOLD_FONT`、`ET_THIN_FONT` 指定对应字体路径，测试自定义字库使用第 0 面。见[本版实测记录](references/verification.md)。
