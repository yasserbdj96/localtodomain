@echo off
rem Builds dist\localtodomain.exe. Run on Windows with Python 3.10+ installed.
cd /d "%~dp0\.."
python -m venv build\.venv-exe || exit /b 1
call build\.venv-exe\Scripts\activate.bat
pip install -q -r client\requirements.txt pyinstaller || exit /b 1
pyinstaller --onefile --noconfirm --name localtodomain --collect-submodules websockets --collect-submodules httpx --add-data "%CD%\VERSION;." --add-data "%CD%\REPO;." --distpath dist --workpath build\.work --specpath build\.work client\localtodomain.py || exit /b 1
echo.
echo Built: dist\localtodomain.exe
