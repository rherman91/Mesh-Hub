// Windows GUI entry point for the portable Python/Tk runtime.
package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"unsafe"
)

func alert(text string) {
	user32 := syscall.NewLazyDLL("user32.dll")
	messageBox := user32.NewProc("MessageBoxW")
	body, _ := syscall.UTF16PtrFromString(text)
	title, _ := syscall.UTF16PtrFromString("Mesh Hub")
	messageBox.Call(0, uintptr(unsafe.Pointer(body)), uintptr(unsafe.Pointer(title)), 0x10)
}

func main() {
	executable, err := os.Executable()
	if err != nil {
		alert("Mesh Hub could not locate its portable folder.")
		return
	}
	folder := filepath.Dir(executable)
	runtime := filepath.Join(folder, "Runtime", "pythonw.exe")
	if _, err := os.Stat(runtime); err != nil {
		alert("Extract the entire Mesh Hub ZIP to a writable folder, then open Mesh Hub.exe.")
		return
	}

	args := []string{"-I", "-B", "-m", "meshhub", "--data-dir", filepath.Join(folder, "data")}
	if len(os.Args) == 3 && os.Args[1] == "--smoke-test" {
		args = append(args, os.Args[1:]...)
	}
	app := exec.Command(runtime, args...)
	app.Dir = folder
	if err := app.Run(); err != nil {
		alert("Mesh Hub could not start or exited with an error. Check that the ZIP was fully extracted to a writable folder.")
		os.Exit(1)
	}
}
