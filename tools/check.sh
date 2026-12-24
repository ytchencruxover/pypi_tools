#!/bin/sh
# 檢查 Python 套件需要的系統 library 是否齊備。
# 先跑這支：若全部 OK，就不需要 install.sh。
miss=0
for so in libgomp.so.1 libglib-2.0.so.0 libgthread-2.0.so.0 libGL.so.1 \
          libxcb.so.1 libodbc.so.2 libSM.so.6 libXext.so.6 libXrender.so.1; do
    # ldconfig 的快取未必涵蓋全部路徑，兩種方式都試
    if ldconfig -p 2>/dev/null | grep -q "[[:space:]]$so " \
       || find /lib /usr/lib -name "$so" -print -quit 2>/dev/null | grep -q .; then
        printf '  OK   %s\n' "$so"
    else
        printf '  缺   %s\n' "$so"; miss=$((miss+1))
    fi
done
if command -v git >/dev/null 2>&1; then printf '  OK   git\n'
else printf '  缺   git（只有 gitpython 需要）\n'; miss=$((miss+1)); fi
echo
if [ "$miss" -eq 0 ]; then echo "全部齊備，不需要 install.sh"; else echo "缺 $miss 項 → 執行 ./install.sh"; fi
exit 0
