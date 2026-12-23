`include "modes.vh"
module seq (input wire clk, output reg [4:0] mode);
localparam PTM_RD    = `MODE_RD ;
localparam PTM_PGM   = `MODE_PGM ;
localparam PTM_LT_RD = `MODE_LT_RD ;
localparam PTM_HT_RD = `MODE_HT_RD ;
always @(posedge clk) mode <= PTM_LT_RD;
endmodule
