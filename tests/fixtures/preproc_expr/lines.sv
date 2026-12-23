// An expression over several lines, with code behind its last one.
module sub(input logic a);
endmodule
module top(input logic a);
`ifdef (A && // first
        /* `else
         */ B) sub w (.a(a));
`else
  sub u (.a(a));
`endif
endmodule
