#!/bin/bash
# Datos ficticios. El contenedor se crea de cero en cada ejecución.
set -euo pipefail
CLAVE='Ficticia-2026'
samba-tool domain provision --realm=PRUEBAS.TEST --domain=PRUEBAS --server-role=dc \
  --dns-backend=SAMBA_INTERNAL --adminpass="$CLAVE" --host-name=dc1 --host-ip=127.0.0.1 \
  >/tmp/provision.log 2>&1 \
  || { cat /tmp/provision.log; exit 1; }

T=/var/lib/samba/private/tls; mkdir -p $T; cd $T
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj '/CN=CA pruebas' \
  -addext 'basicConstraints=critical,CA:TRUE' -keyout ca.key -out ca.pem 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj '/CN=localhost' -keyout key.pem -out c.csr 2>/dev/null
printf 'subjectAltName=IP:127.0.0.1,DNS:ad.pruebas.test' > ext
openssl x509 -req -in c.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 30 -extfile ext \
  -out cert.pem 2>/dev/null
chmod 600 key.pem
sed -i '/\[global\]/a tls keyfile = tls/key.pem\ntls certfile = tls/cert.pem\ntls cafile = tls/ca.pem\nserver services = ldap, cldap, kdc, winbindd, drepl, ntp_signd, kcc' /etc/samba/smb.conf
# Admite enlaces sin cifrar por el 389, para probar esa opción (#59).
sed -i '/\[global\]/a ldap server require strong auth = no' /etc/samba/smb.conf

u() { samba-tool user create "$1" "${2:-$CLAVE}" >/dev/null; }
samba-tool domain passwordsettings set --complexity=off --min-pwd-length=1 --account-lockout-threshold=0 >/dev/null
for n in enlace gestor admin ambos anidado singrupo deshabilitado; do u "$n"; done
for g in solicitudes-gestores solicitudes-admins departamento; do samba-tool group add "$g" >/dev/null; done
samba-tool group addmembers solicitudes-gestores gestor,ambos,deshabilitado,departamento >/dev/null
samba-tool group addmembers solicitudes-admins admin,ambos >/dev/null
samba-tool group addmembers departamento anidado >/dev/null
samba-tool user disable deshabilitado >/dev/null
echo "AD listo"
exec samba --foreground --no-process-group --debug-stdout
