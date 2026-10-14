@echo off
rem Download the models AI-DnD uses into Ollama (needs internet; only once).
rem   gemma4:31b         the Dungeon Master (about 20 GB)
rem   nomic-embed-text   memory search by meaning (about 270 MB, optional)
where ollama >nul 2>nul || (
  echo Ollama isn't installed. Get it from https://ollama.com and run this again.
  pause
  exit /b 1
)
ollama pull gemma4:31b
ollama pull nomic-embed-text
echo.
echo Done. Restart AI-DnD if it's running so it notices the new models.
pause
