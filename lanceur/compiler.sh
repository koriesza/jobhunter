#!/bin/sh
# Recompile JobHunter.exe (à faire seulement si jobhunter.c ou l'icône changent).
# Prérequis (Debian/Ubuntu) : sudo apt install gcc-mingw-w64-x86-64
set -e
cd "$(dirname "$0")"
x86_64-w64-mingw32-windres -c 65001 jobhunter.rc -O coff -o jobhunter_res.o
x86_64-w64-mingw32-gcc -municode -mwindows -Os -s -finput-charset=UTF-8 -o ../JobHunter.exe jobhunter.c jobhunter_res.o
rm -f jobhunter_res.o
echo "JobHunter.exe prêt"
