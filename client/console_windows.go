//go:build windows

package main

import "syscall"

var (
	k32                    = syscall.NewLazyDLL("kernel32.dll")
	procSetConsoleOutputCP = k32.NewProc("SetConsoleOutputCP")
	procSetConsoleCP       = k32.NewProc("SetConsoleCP")
)

// 让 cmd.exe 用 UTF-8 显示中文，不然会是一堆乱码
func initConsole() {
	procSetConsoleOutputCP.Call(uintptr(65001))
	procSetConsoleCP.Call(uintptr(65001))
}
