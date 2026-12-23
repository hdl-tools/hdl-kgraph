`include "defs.svh"
module sub(input logic a);
endmodule
module top(input logic a); `ifdef A sub u (.a(a)); `elsif B sub u (.a(a)); `elsif C sub u (.a(a)); `else sub u (.a(a)); `endif
endmodule
