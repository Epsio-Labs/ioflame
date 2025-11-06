CLANG ?= clang
LLVM_STRIP ?= llvm-strip
# Also passed via build.rs when comping for arm
ARCH := $(shell uname -m | sed 's/x86_64/x86/' | sed 's/aarch64/arm64/')

TARGET := ebpf_probes.o

INCLUDES := -I.
# -g is needed to preserve eBPF BTF data
FLAGS := -g -O2 -target bpf -D__TARGET_ARCH_$(ARCH)
FLAGS += -Wall -Wextra -Wno-unused-parameter

.PHONY: all debug release clean

all: debug

debug: $(TARGET)

release: $(TARGET)
	$(LLVM_STRIP) -g $(TARGET)

$(TARGET): ebpf_probes.c common_types.h vmlinux.h
	$(CLANG) $(FLAGS) $(INCLUDES) -c ebpf_probes.c -o $(TARGET)

clean:
	rm -f $(TARGET)
