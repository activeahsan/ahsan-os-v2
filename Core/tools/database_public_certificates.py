"""Read PUBLIC certificates from the selected DB volume over provider authentication.

Never retrieves server/root private keys or database files. No TLS TOFU.
"""
from pathlib import Path
import getpass
import hashlib
import json
import subprocess
import tempfile
import uuid
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tools.rollout_conversation_v4 import cli
from tools.backup_cloud_snapshot import ROOT, PROJECT, ENVIRONMENT


def main():
    directory=Path(tempfile.mkdtemp(prefix='ahsan-authenticated-public-cert-'))
    identity=Path.home()/'.ssh'/('id_ed25519_ahsan_cert_'+uuid.uuid4().hex)
    private=Ed25519PrivateKey.generate()
    identity.write_bytes(private.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.OpenSSH,serialization.NoEncryption()))
    identity.with_suffix('.pub').write_bytes(private.public_key().public_bytes(serialization.Encoding.OpenSSH,serialization.PublicFormat.OpenSSH))
    subprocess.run(['icacls',str(identity),'/inheritance:r','/grant:r',getpass.getuser()+':F'],capture_output=True,check=True)
    fingerprint=subprocess.run(['ssh-keygen','-lf',str(identity.with_suffix('.pub'))],capture_output=True,text=True,check=True).stdout.split()[1]
    evidence={'source':'authenticated Railway selected PostgreSQL volume','private_keys_downloaded':False}
    try:
        cli('ssh','keys','add','--key',str(identity.with_suffix('.pub')),'--name','Ahsan public database certificate retrieval',input='y\n')
        flags=('volume','-p',PROJECT,'-e',ENVIRONMENT,'-s','553c1f7c-f325-47e3-9793-c93d0cb3e1b2',
               'files','-v','5bf4f692-7540-4cc7-b064-be9c8a198081')
        for name in ('root.crt','server.crt'):
            target=directory/name
            cli(*flags,'download','/certs/'+name,str(target),'--json')
            raw=target.read_bytes()
            if b'PRIVATE KEY' in raw:raise ValueError('Unexpected private material')
            cert=x509.load_pem_x509_certificate(raw)
            try:names=cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
            except x509.ExtensionNotFound:names=[]
            evidence[name]={'path':str(target),'sha256':hashlib.sha256(raw).hexdigest(),
                'subject':cert.subject.rfc4514_string(),'issuer':cert.issuer.rfc4514_string(),
                'dns_names':names,'expires':cert.not_valid_after_utc.isoformat()}
    finally:
        if fingerprint in cli('ssh','keys','list'):cli('ssh','keys','remove',fingerprint,input='y\n')
        evidence['temporary_key_removed_verified']=fingerprint not in cli('ssh','keys','list')
        identity.unlink(missing_ok=True);identity.with_suffix('.pub').unlink(missing_ok=True)
        (ROOT/'data/monitoring/database-public-certificates-20261019.json').write_text(json.dumps(evidence,indent=2),encoding='utf-8')
        print(json.dumps(evidence))


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps({'certificate_retrieval_failed':type(exc).__name__}));raise SystemExit(1) from None
