module sub(input logic a);
endmodule
module top(input logic a);
`ifdef A `ifdef B sub w (.a(a)); `else sub x (.a(a)); `endif `else sub u (.a(a)); `endif
  sub v (.a(a));
endmodule
