`include "macros.svh"
module sub(input logic a);
endmodule
module uses(input logic a);
  `NET `NET `NET
endmodule
module declares(input logic a);
  `NETS
endmodule
module behind(input logic a);
  `PAD wire x; wire x; wire x; wire x;
endmodule
module picks(input logic a);
  `PICK
endmodule
module picks_behind(input logic a);
  `PICK sub r (.a(a)); sub r (.a(a)); sub r (.a(a));
endmodule
