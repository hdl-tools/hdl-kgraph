// Included twice: the guard keeps the second copy out.
module sub(input logic a);
endmodule
module top(input logic a);
`include "guard.svh"
`include "guard.svh"
endmodule
