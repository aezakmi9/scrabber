import os
import sys
import ctypes
import glob

def preload_cuda_libs():
    """Make CTranslate2 find pip-installed CUDA libs (nvidia-*-cu12)."""
    try:
        import nvidia
    except ImportError:
        print("nvidia pip libs not found; skipping CUDA preload")
        return

    # nvidia is a namespace package; __path__ points at each site-packages/nvidia dir
    nvidia_roots = list(nvidia.__path__)

    # Collect .so files (Linux) or .dll files (Windows)
    if sys.platform == "win32":
        libs = []
        for root in nvidia_roots:
            libs += glob.glob(os.path.join(root, "*", "bin", "*.dll"))
        for dll in libs:
            try:
                ctypes.WinDLL(dll)  # Windows: CDLL is fine too for 64-bit
            except OSError as e:
                print(f"WARNING: failed to load {dll}: {e}")
    else:
        # Linux / macOS
        libs = []
        for root in nvidia_roots:
            libs += glob.glob(os.path.join(root, "*", "lib", "*.so*"))

        # Multi-pass: some libs depend on others (e.g. cublas needs cublasLt)
        pending, loaded = list(libs), []
        for _ in range(len(pending) + 1):
            still = []
            for so in pending:
                try:
                    ctypes.CDLL(so, mode=ctypes.RTLD_GLOBAL)
                    loaded.append(so)
                except OSError:
                    still.append(so)  # dependency not loaded yet; retry
            if not still or len(still) == len(pending):
                break
            pending = still
        print(f"CUDA preload: loaded {len(loaded)}/{len(libs)} nvidia .so files")


preload_cuda_libs()