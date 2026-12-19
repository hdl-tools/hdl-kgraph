// #190: async-FIFO style gray pointer crossing. The write pointer is
// registered from a binary-to-gray conversion and synchronized into the read
// domain by a shift-register synchronizer module (an array that shifts into
// itself, like most library syncs). Expect {gray, 2}. The FIFO memory read
// (`mem_q[rd_addr]`) stays unsynchronized (null): its index is a port, not a
// read pointer, and no read pointer crosses back (#218, async_fifo).
module sync_shift #(parameter int W = 1, parameter int STAGES = 2) (
    input  logic         clk,
    input  logic [W-1:0] d,
    output logic [W-1:0] q
);
  logic [W-1:0] sq [STAGES];
  always_ff @(posedge clk) begin
    sq[0] <= d;
    for (int i = 1; i < STAGES; i++) sq[i] <= sq[i-1];
  end
  assign q = sq[STAGES-1];
endmodule

module gray_fifo_top (
    input  logic       wr_clk,
    input  logic       rd_clk,
    input  logic       wr_en,
    input  logic [7:0] wr_data,
    input  logic [1:0] rd_addr,
    output logic [7:0] rd_data,
    output logic [2:0] wr_ptr_rd
);
  logic [2:0] wr_bin_q, wr_bin_d;
  logic [2:0] wr_gray_d;
  logic [2:0] wr_ptr_gray_q;
  logic [7:0] mem_q [4];

  assign wr_bin_d  = wr_bin_q + {2'b0, wr_en};
  assign wr_gray_d = (wr_bin_d >> 1) ^ wr_bin_d;

  always_ff @(posedge wr_clk) begin
    wr_bin_q      <= wr_bin_d;
    wr_ptr_gray_q <= wr_gray_d;
  end

  always_ff @(posedge wr_clk) if (wr_en) mem_q[wr_bin_q[1:0]] <= wr_data;

  sync_shift #(.W(3)) u_wr_ptr_sync (
      .clk(rd_clk),
      .d  (wr_ptr_gray_q),
      .q  (wr_ptr_rd)
  );

  logic [7:0] rd_data_q;
  always_ff @(posedge rd_clk) rd_data_q <= mem_q[rd_addr];
  assign rd_data = rd_data_q;
endmodule
