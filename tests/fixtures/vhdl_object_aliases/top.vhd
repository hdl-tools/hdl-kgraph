library ieee; use ieee.std_logic_1164.all;
entity sink is port (ck, d : in std_logic; q : out std_logic); end;
architecture rtl of sink is
begin
  process (ck) begin if rising_edge(ck) then q <= d; end if; end process;
end;

library ieee; use ieee.std_logic_1164.all;
architecture rtl of top is
  signal q, r : std_logic;
  signal v : std_logic_vector(7 downto 0);
  alias x : std_logic is q;
  alias y is x;                                      -- of an alias
  alias part : std_logic_vector(1 to 4) is v(6 downto 3);
  alias bit2 is part(2);                             -- v(5)
  alias ck_b is eks(0);                              -- cks(1)
  alias clear : std_logic is rst;
begin
  process (ck_a) begin
    if rising_edge(ck_a) then x <= d; bit2 <= d; px <= d; end if;
  end process;
  process (ck_b, clear)
    alias z is q;
  begin
    if clear = '1' then r <= '0'; elsif rising_edge(ck_b) then r <= z; end if;
  end process;
  o(7) <= px when rising_edge(ck_b);
  u : entity work.sink port map (ck => eks(0), d => part(2), q => o(0));
  g : for i in part'range generate
    s : entity work.sink port map (ck => ck_a, d => r, q => part(i));
  end generate;
end;
