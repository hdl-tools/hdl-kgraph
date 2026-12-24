// #498: two files define `top` and include one header with the instance `w`.
module top (input logic a);
  `include "body.svh"
endmodule
