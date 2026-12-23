module sub(input logic a);
endmodule
module top(input logic a);
  // not a comment opener: /*
  initial $display("nor here: /* ");
  initial $display("nor in a continued \
one: /* ");
  wire \esc/*aped ;
`ifdef A
  sub w (.a(a));
`else
  sub u (.a(a));
`endif
  /* "a string does not hide this: */
  sub v (.a(a));
endmodule
