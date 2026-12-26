# Source this in a test shell: the scripts then talk to moto on this PC, never to AWS, and record the account in a
# throwaway folder. Two tests at the same time need two of these, with another MOTO_PORT.
#   docker run -d --name archi-setup-moto -p 127.0.0.1:5055:5000 motoserver/moto:latest
# shellcheck shell=bash
throwaway=$(mktemp -d)
throwaway=$(cygpath -m "$throwaway" 2>/dev/null || echo "$throwaway")   # Git Bash only
export HOME=$throwaway AWS_ENDPOINT_URL=http://127.0.0.1:${MOTO_PORT:-5055} AWS_CONFIG_FILE=$throwaway/config AWS_SHARED_CREDENTIALS_FILE=$throwaway/credentials
printf '[profile archi]\nregion = ap-northeast-2\n' >"$AWS_CONFIG_FILE"
printf '[archi]\naws_access_key_id = fake\naws_secret_access_key = fake\n' >"$AWS_SHARED_CREDENTIALS_FILE"
