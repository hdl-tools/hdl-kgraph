// #822: primary inputs that set_input_delay -clock puts in a clock domain.
module top (
    input  logic clka,
    input  logic clkb,
    input  logic din_b,  // CB, read by a clka flop: unsynchronized
    input  logic sin_b,  // CB, through a 2-flop synchronizer on clka
    input  logic din_q,  // CB written as -clock [get_clocks CB]
    input  logic din_x,  // -clock names no clock: not read
    output logic q,
    output logic m2,
    output logic ob,
    output logic qq,
    output logic qx
);
  always_ff @(posedge clka) q <= din_b;
  logic m1;
  always_ff @(posedge clka) begin
    m1 <= sin_b;
    m2 <= m1;
  end
  always_ff @(posedge clkb) ob <= din_b;  // same clock: no crossing
  always_ff @(posedge clka) qq <= din_q;
  always_ff @(posedge clka) qx <= din_x;
endmodule
