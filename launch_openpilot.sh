#!/usr/bin/env bash
export ATHENA_HOST='ws://athena.mr-one.cn'
export API_HOST='http://res.mr-one.cn'
# Skip onboarding on startup
echo -n "2" > ${PARAMS_ROOT:-/data/params}/d/HasAcceptedTerms
echo -n "1.0" > ${PARAMS_ROOT:-/data/params}/d/HasAcceptedTermsSP
echo -n "0.2.0" > ${PARAMS_ROOT:-/data/params}/d/CompletedTrainingVersion
echo -n "1" > ${PARAMS_ROOT:-/data/params}/d/IsMetric




# Force device timezone to Asia/Shanghai (Beijing)
sudo ln -sf /usr/share/zoneinfo/Asia/Shanghai /data/etc/localtime
sudo sh -c 'echo Asia/Shanghai > /data/etc/timezone'
export TZ="Asia/Shanghai"
exec ./launch_chffrplus.sh
