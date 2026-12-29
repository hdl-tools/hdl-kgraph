// #821: data qualified by a synchronized select, through a mux or a gate.
module top(input clka, input clkb, input clkc, input [7:0] din, input [7:0] din2,
           input vld, input p, input pc,
           output reg [7:0] dout, output reg pq, output reg [7:0] dout2,
           output reg po, output reg [7:0] draw, output reg [7:0] dboth,
           output reg pcq, output reg plog);
  reg [7:0] data_a, data_b; reg v_a, pulse_a;
  always @(posedge clka) begin data_a <= din; data_b <= din2; v_a <= vld; pulse_a <= p; end
  reg pulse_c;
  always @(posedge clkc) pulse_c <= pc;
  reg s1, s2;
  always @(posedge clkb) begin s1 <= v_a; s2 <= s1; end
  // Qualified: a hold mux, an AND gate, an OR gate, an enable.
  wire [7:0] next = s2 ? data_a : dout;
  always @(posedge clkb) dout <= next;
  wire g = s2 & pulse_a;
  always @(posedge clkb) pq <= g;
  wire o = !s2 || pulse_a;
  always @(posedge clkb) po <= o;
  always @(posedge clkb) if (s2) dout2 <= data_a;
  // Not qualified: the raw control, data on both arms, another clock, logic.
  wire [7:0] nraw = v_a ? data_a : draw;
  always @(posedge clkb) draw <= nraw;
  wire [7:0] nboth = s2 ? data_a : data_b;
  always @(posedge clkb) dboth <= nboth;
  wire gc = s2 & pulse_c;
  always @(posedge clkb) pcq <= gc;
  wire gl = s2 & pulse_a;
  always @(posedge clkb) plog <= gl ^ plog;
endmodule
