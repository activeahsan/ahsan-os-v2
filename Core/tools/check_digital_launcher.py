"""Run only a harmless dummy setup, including spaces/apostrophes and System32 cwd."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

def main():
    source=Path(__file__).resolve().parents[1]/'integrations/activitywatch/Start Setup.cmd'
    with tempfile.TemporaryDirectory(prefix="Ahsan setup's test ") as directory:
        folder=Path(directory)
        shutil.copy2(source,folder/source.name)
        # No pairing/provider/process changes; validates only CMD-to-PowerShell path handling.
        (folder/'Setup.ps1').write_text("Write-Output 'AHSAN_SYNTHETIC_SETUP_REACHED'; exit 0\n",encoding='ascii')
        result=subprocess.run(['cmd.exe','/d','/c',str(folder/source.name)],cwd=Path(os.environ['SystemRoot'])/'System32',input='\n',capture_output=True,text=True,timeout=15)
        assert result.returncode==0 and 'AHSAN_SYNTHETIC_SETUP_REACHED' in result.stdout, 'Launcher path resolution failed'
        (folder/'Setup.ps1').unlink()
        missing=subprocess.run(['cmd.exe','/d','/c',str(folder/source.name)],cwd=Path(os.environ['SystemRoot'])/'System32',input='\n',capture_output=True,text=True,timeout=15)
        assert missing.returncode==1 and 'Extract the entire' in missing.stdout,'Missing-script guidance failed'
    print(json.dumps({'passed':2,'system32_cwd':True,'spaces_and_apostrophe':True,'real_setup_executed':False}))

if __name__=='__main__':main()
