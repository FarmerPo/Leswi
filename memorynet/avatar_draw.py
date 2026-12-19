"""Draw a member's character avatar with Codex's image generation (the user's own ChatGPT plan).

The ChatGPT sign-in used for GPT refuses image generation; Codex can draw. Codex only draws (read-only sandbox)
and Leswi takes the picture from Codex's own picture folder, as for every drawing (connectors.CLIConnector).
"""
from .accounting import Accounting
from .connectors import CLIConnector, resolve

STYLE = ('原创的动漫 Q 版头像角色，和同一套里其他角色画风统一：干净的平涂赛璐璐风格，头部和肩膀，正面，居中，纯色浅色背景，方形，'
         '适合做圆形头像，不要任何文字，不要使用任何公司 logo，也不要模仿已有的同人图。')


def prompt_for(label, description):
    return ('用你的图片生成功能画 1 张图。画好后不用保存、复制或移动文件，也不要运行任何命令，宿主会自己取图。最后只回复“画好了”。\n'
            f'内容：{STYLE}这个角色代表 AI 助手“{label}”。' + (description or '根据这个名字自由设计性格、发色和一个小发饰，让它一眼能认出来。'))


def draw(label, description='', timeout=900, account=None):
    if not resolve('codex'):
        raise RuntimeError('没有找到 Codex 命令行工具，画不了头像。')
    drawn = []
    account = account if account is not None else Accounting(None, 'codex', 'draw')
    account.send(CLIConnector('codex', timeout=timeout), prompt_for(label, description), drawn=drawn)
    if not drawn:
        raise RuntimeError('Codex 这次没有画出图片。')
    return drawn[0][1]
