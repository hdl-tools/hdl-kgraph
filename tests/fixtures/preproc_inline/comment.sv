module sub(input logic a);
endmodule
module top(input logic a);
`ifdef A sub w (.a(a)); /* `else */ `else sub u (.a(a)); `endif // `ifdef X
  /* a note, not code:
     sub q (.a(a)); `ifdef B sub r (.a(a)); `endif
  */
  sub v (.a(a));
endmodule
