package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	_ "embed"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"unsafe"
)

//go:embed runtime.zip
var bundle []byte

func unpack(dest string) error {
	r, err := zip.NewReader(bytes.NewReader(bundle), int64(len(bundle)))
	if err != nil {
		return err
	}
	for _, f := range r.File {
		if !filepath.IsLocal(f.Name) {
			return fmt.Errorf("invalid path")
		}
		path := filepath.Join(dest, f.Name)
		if err = os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			return err
		}
		src, e := f.Open()
		if e != nil {
			return e
		}
		out, e := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_EXCL, 0600)
		if e != nil {
			src.Close()
			return e
		}
		_, e = io.Copy(out, src)
		src.Close()
		err = out.Close()
		if e != nil {
			return e
		}
		if err != nil {
			return err
		}
	}
	return nil
}
func start() error {
	base, err := os.UserCacheDir()
	if err != nil {
		return err
	}
	base = filepath.Join(base, "MemoShuttle", "runtime")
	if err = os.MkdirAll(base, 0700); err != nil {
		return err
	}
	digest := sha256.Sum256(bundle)
	dest := filepath.Join(base, fmt.Sprintf("%x", digest[:8]))
	if _, err = os.Stat(dest); os.IsNotExist(err) {
		tmp, e := os.MkdirTemp(base, "install-")
		if e != nil {
			return e
		}
		defer os.RemoveAll(tmp)
		if err = unpack(tmp); err != nil {
			return err
		}
		if err = os.Rename(tmp, dest); err != nil {
			if _, e = os.Stat(dest); e != nil {
				return err
			}
		}
	}
	py := filepath.Join(dest, "python")
	cmd := exec.Command(filepath.Join(py, "pythonw.exe"), "-I", "-B", filepath.Join(dest, "app", "app.py"))
	cmd.Dir = dest
	cmd.Env = append(os.Environ(), "TCL_LIBRARY="+filepath.Join(py, "tcl", "tcl8.6"), "TK_LIBRARY="+filepath.Join(py, "tcl", "tk8.6"))
	return cmd.Run()
}
func main() {
	if err := start(); err != nil {
		msg, _ := syscall.UTF16PtrFromString("Не удалось запустить MemoShuttle. Проверьте свободное место и доступ к профилю.\n" + err.Error())
		title, _ := syscall.UTF16PtrFromString("MemoShuttle")
		syscall.NewLazyDLL("user32.dll").NewProc("MessageBoxW").Call(0, uintptr(unsafe.Pointer(msg)), uintptr(unsafe.Pointer(title)), 16)
	}
}
