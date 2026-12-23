module sub(input logic a);
endmodule
module top(input logic a);
`include "body.svh" sub v (.a(a));
endmodule
