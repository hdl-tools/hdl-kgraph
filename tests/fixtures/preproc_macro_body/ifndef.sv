module sub(input logic a);
endmodule
`define PICK `ifndef A sub u (.a(a)); `else sub w (.a(a)); `endif
module top(input logic a);
  `PICK
  sub v (.a(a));
endmodule
