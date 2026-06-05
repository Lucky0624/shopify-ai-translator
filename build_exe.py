import PyInstaller.__main__
import os
import sys

project_root = os.path.dirname(os.path.abspath(__file__))
os.chdir(project_root)

print(f"Starting build in: {project_root}")

add_data_sep = ";" if sys.platform.startswith("win") else ":"

params = [
    'app.py',
    '--onefile',
    '--windowed',
    '--name=ShopifyAI-Translator',
    f'--add-data={os.path.join(project_root, "web")}{add_data_sep}web',
    '--hidden-import=database',
    '--hidden-import=translation_memory',
    '--hidden-import=utils.ai_rate_limiter',
    '--hidden-import=utils.crypto',
    '--hidden-import=utils.html_parser',
    '--hidden-import=utils.rate_limiter',
    '--hidden-import=utils.retry',
    '--hidden-import=utils.stats_tracker',
    '--hidden-import=seo_glossary',
    '--hidden-import=openai',
    '--clean',
    '--noconfirm',
    '--workpath=build_tmp',
    '--distpath=dist',
]

print(f"PyInstaller parameters: {params}")

PyInstaller.__main__.run(params)

print("\n" + "="*50)
print("打包完成！")
print(f"可执行文件位于: {os.path.join(project_root, 'dist', 'ShopifyAI-Translator.exe')}")
print("="*50)
