module sub(input logic a);
endmodule
module top(input logic a);
`ifndef A sub u (.a(a)); `else sub w (.a(a)); `endif
  sub v (.a(a));
endmodule
