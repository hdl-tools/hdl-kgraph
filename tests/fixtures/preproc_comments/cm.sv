module sub(input logic a);
endmodule
module top(input logic a);
/* old code:
`ifdef A
*/
  sub w (.a(a));
  sub v (.a(a));
endmodule
