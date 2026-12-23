// The macros macros.sv uses: tests edit their text, which moves the output's
// rows and columns but no declaration of macros.sv.
`define PAD wire pad;
`define NET wire n;
`define NETS wire m; wire m; wire m; wire m;
`define PICK `ifdef A sub p (.a(a)); `elsif B sub p (.a(a)); `else sub p (.a(a)); `endif
