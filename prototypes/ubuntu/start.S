# x86-64 ELF process entry for the minimal Jammy build only.
.text
.global _start
.type _start,@function
_start:
    xor %ebp, %ebp
    mov %rdx, %r9
    pop %rsi
    mov %rsp, %rdx
    and $-16, %rsp
    sub $8, %rsp
    push %rsp
    xor %ecx, %ecx
    xor %r8d, %r8d
    lea main(%rip), %rdi
    call __libc_start_main@PLT
    hlt
.section .note.GNU-stack,"",@progbits
