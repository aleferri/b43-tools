; arch: 15
; expect: .equiv takes two 16-bit numbers
.equiv 70000, 2
entry:
	jmp	entry
