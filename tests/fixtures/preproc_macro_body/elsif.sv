module sub(input logic a);
endmodule
`define PICK `ifdef A sub w (.a(a)); `elsif B sub x (.a(a)); `else sub u (.a(a)); `endif
module top(input logic a);
  `PICK
  sub v (.a(a));
endmodule
