module sub(input logic a);
endmodule
module top(input logic a);
`ifdef A sub w (.a(a)); initial $display("`endif `else"); `else sub u (.a(a)); `endif
  sub v (.a(a));
endmodule
